"""Forecast how many trips start at each station each day.

`forecast_stations` fits one SARIMA or Prophet model per station. `baseline_stations`
is the past average to compare it with. Both read ridership only through `History`.
"""
from __future__ import annotations

import logging
import multiprocessing
import threading
import warnings
from collections.abc import Iterable, Iterator
from concurrent.futures import ProcessPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, timedelta
from functools import partial
from itertools import product
from pathlib import Path
from typing import Literal

import numpy as np
import pandas as pd
from statsmodels.tsa.statespace.sarimax import SARIMAX

from crowding.contract import is_sunday_service, other_holidays
from crowding.source import DATE_DTYPE, History
from machine_learning_files.bart_stations import CODES

STATIONS = sorted(CODES)

WEEK = 7
SUNDAY = 6
YEAR_DAYS = 365.25
# Fixed, so a date's Fourier terms never depend on where the history starts.
FOURIER_START = pd.Timestamp("2022-01-01")

# Well above what the fits need on made-up data: about 30-50 iterations. The
# statsmodels default of 50 is too close to that.
SARIMA_MAX_ITERATIONS = 200
PROPHET_MAX_ITERATIONS = 10_000   # Prophet's own default
PROPHET_SEED = 2026
# Prophet uses Newton instead of L-BFGS when it fits fewer days than this.
PROPHET_LBFGS_DAYS = 100

LIBRARY_LOGGERS = ("prophet", "prophet.models", "prophet.plot", "cmdstanpy")


class FitFailed(RuntimeError):
    """A station's model raised an error or gave a forecast that is not finite.

    `error_type` is the original error's type name, or `NonFiniteForecast`. The original
    error and its message are never kept or chained, because they can hold ridership.
    """

    def __init__(self, station: str, error_type: str = "unknown error") -> None:
        # Pickle rebuilds an error from the arguments passed on here, so pass on both.
        super().__init__(station, error_type)
        self.station = station
        self.error_type = error_type

    def __str__(self) -> str:
        return f"station {self.station}: the fit or forecast failed ({self.error_type})"


@dataclass(frozen=True)
class StationSpec:
    """One candidate model. `params` holds only JSON types and can rebuild the model."""
    kind: Literal["sarima", "prophet"]
    params: dict


@dataclass(frozen=True, eq=False)
class StationForecast:
    rows: pd.DataFrame                    # service_date, station, riders
    warnings: dict[str, tuple[str, ...]]  # all 50 stations, usually with no warnings


@dataclass(frozen=True, eq=False)
class _Regressors:
    """The same for every station. `future` is every day from the day after the last
    full day to the last target day."""
    train: pd.DataFrame
    future: pd.DataFrame
    notes: tuple[str, ...]   # columns that were left out


@dataclass(frozen=True, eq=False)
class _Result:
    riders: np.ndarray | None   # one per future day, or None if the fit failed
    warnings: tuple[str, ...] = ()
    error_type: str = ""        # set only if the fit failed


def candidates(cfg: dict) -> list[StationSpec]:
    """Every candidate in tie-break order: an earlier one wins a tie."""
    sarima, prophet = cfg["candidates"]["sarima"], cfg["candidates"]["prophet"]
    # The lists are copied, so changing the config later cannot change a spec.
    specs = [StationSpec("sarima", {"order": list(order),
                                    "seasonal_order": list(sarima["seasonal_order"]),
                                    "fourier_k": k})
             for order, k in product(sarima["order"], sarima["fourier_k"])]
    specs += [StationSpec("prophet", {"yearly_order": order, "changepoint_prior_scale": scale})
              for order, scale in product(prophet["yearly_order"],
                                          prophet["changepoint_prior_scale"])]
    return specs


# --- Inputs ------------------------------------------------------------------


def _check_days(history: History, days: list[date]) -> None:
    if not days:
        raise ValueError("days is empty")
    if len(set(days)) != len(days):
        raise ValueError("days has duplicates")
    if min(days) <= history.last_full_day:
        raise ValueError(f"{min(days)} is not after the last full day, {history.last_full_day}")


def _check_spec(spec: StationSpec) -> None:
    if spec.kind not in ("sarima", "prophet"):
        raise ValueError(f"unknown kind: {spec.kind!r}")
    if spec.kind == "sarima" and spec.params["seasonal_order"][3] != WEEK:
        raise ValueError(f"the season must be {WEEK} days, "
                         f"got {spec.params['seasonal_order'][3]}")


def _daily_riders(history: History) -> pd.DataFrame:
    """Riders with one row per stored day, oldest first, and one column per station."""
    table = history.station_days().pivot(index="service_date", columns="station",
                                         values="riders")
    return table[STATIONS]


def _rows(days: list[date], riders: np.ndarray) -> pd.DataFrame:
    """Turn one row per day and one column per station into long rows."""
    return pd.DataFrame({
        "service_date": np.repeat(np.array(days, dtype=DATE_DTYPE), len(STATIONS)),
        "station": STATIONS * len(days),
        "riders": np.asarray(riders, dtype=float).ravel()})


def _fourier(days: pd.DatetimeIndex, k: int) -> pd.DataFrame:
    """`k` yearly sine and cosine pairs."""
    angle = 2 * np.pi * (days - FOURIER_START).days.to_numpy() / YEAR_DAYS
    return pd.DataFrame({f"{name}{i}": wave(i * angle) for i in range(1, k + 1)
                         for name, wave in (("sin", np.sin), ("cos", np.cos))}, index=days)


def _holiday_flags(days: pd.DatetimeIndex, cfg: dict) -> pd.DataFrame:
    dates = [stamp.date() for stamp in days]
    other = other_holidays(dates[0], dates[-1], cfg)
    return pd.DataFrame({
        "sunday_service": [float(is_sunday_service(day, cfg)) for day in dates],
        "other_holiday": [float(day in other) for day in dates]}, index=days)


def _regressors(train_days: pd.DatetimeIndex, last: date, spec: StationSpec,
                cfg: dict) -> _Regressors:
    days = pd.date_range(train_days[0], last, unit="us")
    table = _holiday_flags(days, cfg)
    if spec.kind == "sarima":
        table = pd.concat([_fourier(days, spec.params["fourier_k"]), table], axis=1)
    train, future = table.iloc[:len(train_days)], table.iloc[len(train_days):]
    # A column that never changes has no effect to estimate.
    constant = [name for name in table if train[name].nunique() < 2]
    notes = tuple(f"{name} never changes in the fit history, so it was left out"
                  for name in constant)
    return _Regressors(train.drop(columns=constant), future.drop(columns=constant), notes)


# --- One station -------------------------------------------------------------


@contextmanager
def _quiet_library_logs() -> Iterator[None]:
    """Drop what Prophet and cmdstanpy log from this thread.

    These are only filters, so levels, handlers and other threads' messages do not
    change. No warning text comes from these logs, because a worker process can have
    different log levels from its parent.
    """
    this_thread = threading.get_ident()

    def from_another_thread(record: logging.LogRecord) -> bool:
        return threading.get_ident() != this_thread

    loggers = [logging.getLogger(name) for name in LIBRARY_LOGGERS]
    for logger in loggers:
        logger.addFilter(from_another_thread)
    try:
        yield
    finally:
        for logger in loggers:
            logger.removeFilter(from_another_thread)


def _forecast_sarima(log_riders: np.ndarray, inputs: _Regressors,
                     params: dict) -> tuple[np.ndarray, list[str]]:
    model = SARIMAX(
        # Arrays, because statsmodels warns about a date index with no frequency.
        log_riders, exog=inputs.train.to_numpy(),
        order=tuple(params["order"]), seasonal_order=tuple(params["seasonal_order"]),
        # With seasonal differencing, a constant is a steady drift. With d=1 as well,
        # the drift keeps growing.
        trend="n",
        # Without these limits, a fit can reach explosive values (see arima.py).
        enforce_stationarity=True, enforce_invertibility=True,
        # Work out the variance directly instead of searching for it. On made-up data,
        # this gave nearly the same likelihood in about a third of the time.
        concentrate_scale=True)
    # L-BFGS has no random steps, and starts from values worked out from the data.
    # Only a point forecast is needed, so the parameter covariance is skipped.
    fit = model.fit(method="lbfgs", maxiter=SARIMA_MAX_ITERATIONS, cov_type="none",
                    disp=False)
    notes = [] if fit.mle_retvals["converged"] else ["SARIMA did not converge"]
    return np.asarray(fit.forecast(len(inputs.future), exog=inputs.future.to_numpy())), notes


def _prophet_convergence(stan_fit: object | None, fitted_days: int) -> list[str]:
    """Read convergence from the fit. Its log message has the command and file paths."""
    if stan_fit is None:   # Prophet skips the fit when every value is the same
        return []
    notes = []
    if not stan_fit.converged:
        notes.append("Prophet did not converge: the line search failed")
    # Stan counts reaching the limit as a normal finish and only says so in its console output.
    elif "Maximum number of iterations hit" in Path(stan_fit.runset.stdout_files[0]).read_text():
        notes.append("Prophet did not converge: it reached the iteration limit")
    if (stan_fit.metadata.cmdstan_config["algorithm"] == "newton"
            and fitted_days >= PROPHET_LBFGS_DAYS):
        notes.append("Prophet's L-BFGS fit failed, so it used Newton instead")
    return notes


def _forecast_prophet(log_riders: np.ndarray, inputs: _Regressors,
                      params: dict) -> tuple[np.ndarray, list[str]]:
    from prophet import Prophet

    model = Prophet(
        yearly_seasonality=params["yearly_order"], weekly_seasonality=True,
        daily_seasonality=False, changepoint_prior_scale=params["changepoint_prior_scale"],
        uncertainty_samples=0)
    for name in inputs.train:
        model.add_regressor(name, standardize=False)
    try:
        model.fit(inputs.train.assign(ds=inputs.train.index, y=log_riders),
                  seed=PROPHET_SEED, iter=PROPHET_MAX_ITERATIONS)
        notes = _prophet_convergence(model.stan_fit, len(log_riders))
    finally:
        # Otherwise each fit's files stay on disk until the process ends.
        model.stan_backend.cleanup()
    forecast = model.predict(inputs.future.assign(ds=inputs.future.index))
    return forecast["yhat"].to_numpy(), notes


_MODELS = {"sarima": _forecast_sarima, "prophet": _forecast_prophet}


def _forecast_station(inputs: _Regressors, spec: StationSpec, riders: np.ndarray) -> _Result:
    """Fit one station and forecast every future day. Worker processes import this.

    A failure is returned, not raised. A process pool attaches the worker's traceback to
    a raised error, and that can include the library's message. Only the types of library
    errors and warnings are kept, because their text can hold ridership or file paths.
    """
    if not riders.any():
        return _Result(np.zeros(len(inputs.future)),
                       ("no riders in the fit history, so the forecast is 0",))
    forecast, notes, error_type = None, [], ""
    with _quiet_library_logs():
        if spec.kind == "prophet":
            # What the first import logs or warns about is not about this station,
            # and which station runs first depends on the worker. So import it first.
            import cmdstanpy  # noqa: F401
            import prophet  # noqa: F401
        with warnings.catch_warnings(record=True) as caught:
            # "always" also stops `-W error` from turning a warning into a failure.
            warnings.simplefilter("always")
            # Cleanup of unrelated objects can raise these at any time.
            warnings.simplefilter("ignore", ResourceWarning)
            try:
                log_forecast, notes = _MODELS[spec.kind](np.log1p(riders), inputs, spec.params)
                forecast = np.expm1(log_forecast)
                # expm1 can overflow. Check both, because expm1(-inf) is finite.
                if not (np.isfinite(log_forecast).all() and np.isfinite(forecast).all()):
                    error_type = "NonFiniteForecast"
            except Exception as e:
                error_type = type(e).__name__
    if error_type:
        return _Result(None, error_type=error_type)
    found = [*inputs.notes, *notes, *(w.category.__name__ for w in caught)]
    return _Result(np.maximum(forecast, 0.0), tuple(dict.fromkeys(found)))


# --- All stations ------------------------------------------------------------


def _check_results(results: Iterable[_Result]) -> list[_Result]:
    """Stop at the first failure in station order, not the first to finish."""
    done = []
    for station, result in zip(STATIONS, results):
        if result.error_type:
            raise FitFailed(station, result.error_type)
        done.append(result)
    return done


def forecast_stations(history: History, days: list[date], spec: StationSpec, cfg: dict,
                      workers: int = 1) -> StationForecast:
    """Forecast each station's riders on `days`, which must be after the last full day.

    The fit uses `history_start` to `history.last_full_day`. Any failed station raises
    `FitFailed`. With more than one worker, a script must call this from under
    `if __name__ == "__main__":`, because each worker imports the script.
    """
    if workers < 1:
        raise ValueError(f"workers must be at least 1, got {workers}")
    _check_days(history, days)
    _check_spec(spec)
    riders = _daily_riders(history).loc[pd.Timestamp(cfg["history_start"]):]
    if riders.empty:
        raise ValueError(f"history_start {cfg['history_start']} is after the last full day, "
                         f"{history.last_full_day}")

    inputs = _regressors(riders.index, max(days), spec, cfg)
    forecast = partial(_forecast_station, inputs, spec)
    columns = [riders[station].to_numpy() for station in STATIONS]
    # No thread limits: these matrices are small. On an 8-core Mac (Accelerate), SARIMA
    # used about one core and gave the same bytes with threading on and off.
    if workers == 1:
        results = _check_results(map(forecast, columns))
    else:
        # The default start method depends on the platform and Python version. "spawn"
        # works on all of them and never copies a parent that has threads running.
        with ProcessPoolExecutor(min(workers, len(STATIONS)),
                                 mp_context=multiprocessing.get_context("spawn")) as pool:
            try:
                results = _check_results(pool.map(forecast, columns))
            finally:
                pool.shutdown(cancel_futures=True)   # after a failure, skip the rest

    table = pd.DataFrame(dict(zip(STATIONS, (r.riders for r in results))),
                         index=inputs.future.index)
    wanted = sorted(days)
    return StationForecast(_rows(wanted, table.loc[pd.DatetimeIndex(wanted)]),
                           {s: r.warnings for s, r in zip(STATIONS, results)})


# --- Baseline ----------------------------------------------------------------


def comparable_days(history: History, day: date, n: int, cfg: dict) -> list[date]:
    """The last `n` comparable stored days for a future `day`, oldest first.

    They have the same weekday and are not either kind of holiday. A Sunday-service
    holiday uses Sundays instead. Any other holiday uses its normal weekday.
    """
    return comparable_days_for(history, [day], n, cfg)[day]


def comparable_days_for(history: History, days: list[date], n: int,
                        cfg: dict) -> dict[date, list[date]]:
    """`comparable_days` for each of `days`, looking up the other holidays only once."""
    _check_days(history, days)
    others = other_holidays(history.first_day, history.last_full_day, cfg)
    return {day: _comparable_days(history, day, n, cfg, others) for day in days}


def _comparable_days(history: History, day: date, n: int, cfg: dict,
                     others: set[date]) -> list[date]:
    """`comparable_days` for a checked day, with the other holidays already looked up."""
    if n < 1:
        raise ValueError(f"n must be at least 1, got {n}")
    weekday = SUNDAY if is_sunday_service(day, cfg) else day.weekday()
    first, last = history.first_day, history.last_full_day
    found = []
    candidate = last - timedelta(days=(last.weekday() - weekday) % WEEK)
    while candidate >= first and len(found) < n:
        if candidate not in others and not is_sunday_service(candidate, cfg):
            found.append(candidate)
        candidate -= timedelta(days=WEEK)
    if len(found) < n:
        raise ValueError(f"only {len(found)} comparable days for {day} between {first} "
                         f"and {last}, need {n}")
    return found[::-1]


def baseline_stations(history: History, days: list[date], n: int, cfg: dict) -> pd.DataFrame:
    """Average riders over each day's `n` comparable days. Returns the same columns as
    `StationForecast.rows`. Days with no riders count as 0."""
    past = comparable_days_for(history, days, n, cfg)
    wanted = sorted(days)
    riders = _daily_riders(history)
    return _rows(wanted, [riders.loc[pd.DatetimeIndex(past[day])].mean() for day in wanted])
