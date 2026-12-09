"""Daily station forecasts and the past-average baseline. All ridership here is made up."""
import copy
import json
import logging
import multiprocessing
import pickle
import subprocess
import sys
import threading
import traceback
import warnings
from dataclasses import asdict
from datetime import date, timedelta
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from crowding import stations
from crowding.contract import cutoff_for, load_config, month_days
from crowding.source import STATION_DTYPE, History, station_days, write_months
from crowding.stations import (
    FitFailed,
    StationSpec,
    baseline_stations,
    candidates,
    comparable_days,
    comparable_days_for,
    forecast_stations,
)
from machine_learning_files.bart_stations import CODES

CFG = load_config()
MONTH = "2026-11"
CUTOFF = cutoff_for(MONTH)          # September 30
LAST_FULL_DAY = date(2026, 9, 29)   # the files are calendar-dated, so the cutoff day is open
DAYS = month_days(MONTH)
FIRST = date(2025, 9, 1)
LAST = date(2026, 12, 31)
# The only stations with riders in `root`, so only these need a real fit.
BUSY = ["EM", "MT", "12"]
SPECS = candidates(CFG)
SARIMA_SPEC, PROPHET_SPEC = SPECS[0], SPECS[4]
BOTH = pytest.mark.parametrize("spec", [SARIMA_SPEC, PROPHET_SPEC], ids=lambda s: s.kind)
# Distinctive made-up text. Tests must use these names, not the values, on any line
# that could appear in a traceback.
ODD_VALUE = "QZ7X7654321"
ODD_PATH = "/tmp/made-up-QZ7X"
# The libraries put a bad setting's value in their error messages. Unlike a patched
# function, a bad setting also reaches worker processes.
BAD_SPECS = [StationSpec("sarima", {**SARIMA_SPEC.params, "order": [ODD_VALUE, 0, 1]}),
             StationSpec("prophet", {**PROPHET_SPEC.params, "yearly_order": ODD_VALUE})]


def days_between(first, last):
    return [first + timedelta(days=i) for i in range((last - first).days + 1)]


def made_trips(codes, first=FIRST, last=LAST):
    """Made-up daily trips with a weekly pattern, a trend and noise. Each station-day has
    one trip row at 8 AM and one at 1 AM, which is dated the next day. So the day after
    `last` is in the files too, and the last evening is complete."""
    days = pd.DatetimeIndex(days_between(first, last))
    rng = np.random.default_rng(7)
    frames = []
    for i, code in enumerate(codes):
        level = (400 + 50 * i) * np.where(days.dayofweek < 5, 1.0, 0.5)
        level = level * (1 + 0.2 * np.arange(len(days)) / len(days))
        for hour, share in ((8, 0.9), (25, 0.1)):
            frames.append(pd.DataFrame({
                "calendar_date": days + pd.Timedelta(days=hour // 24), "service_date": days,
                "origin": code, "destination": "EM" if code != "EM" else "MT",
                "service_hour": hour, "riders": 1 + rng.poisson(level * share)}))
    trips = pd.concat(frames, ignore_index=True)
    return trips.astype({"origin": STATION_DTYPE, "destination": STATION_DTYPE})


def write_root(path, trips):
    write_months(trips, path, date_meaning="calendar")
    return path


def history_of(path, trips, cutoff=CUTOFF):
    return History.until(write_root(path, trips), cutoff)


@pytest.fixture(scope="module")
def quiet_trips():
    return made_trips(BUSY)


@pytest.fixture
def root(tmp_path, quiet_trips):
    """Only the BUSY stations have riders."""
    return write_root(tmp_path / "quiet", quiet_trips)


@pytest.fixture(scope="module")
def small(tmp_path_factory, quiet_trips):
    """Read-only history where only the BUSY stations have riders."""
    return history_of(tmp_path_factory.mktemp("small"), quiet_trips)


@pytest.fixture(scope="module")
def first_run(small):
    """One-worker forecasts, shared because SARIMA fits are slow."""
    done = {}

    def run(spec):
        if spec.kind not in done:
            done[spec.kind] = forecast_stations(small, DAYS, spec, CFG)
        return done[spec.kind]
    return run


@pytest.fixture(scope="module")
def all_trips():
    return made_trips(CODES)


@pytest.fixture(scope="module")
def history(tmp_path_factory, all_trips):
    """Read-only history where all 50 stations have riders."""
    return history_of(tmp_path_factory.mktemp("all"), all_trips)


def fake_result(value=5.0):
    return SimpleNamespace(mle_retvals={"converged": True},
                           forecast=lambda n, exog: np.full(n, value))


@pytest.fixture
def sarimax_spy(monkeypatch):
    """Record every SARIMAX call and return a cheap fake result."""
    spy = SimpleNamespace(calls=[])

    def fake(endog, exog=None, **settings):
        spy.calls.append((endog, exog, settings))
        spy.order, spy.seasonal_order = settings["order"], settings["seasonal_order"]
        return SimpleNamespace(fit=lambda **kwargs: fake_result())

    monkeypatch.setattr(stations, "SARIMAX", fake)
    return spy


def assert_same(a, b):
    pd.testing.assert_frame_equal(a.rows, b.rows, check_exact=True)
    assert a.warnings == b.warnings


def assert_full(rows, days):
    """One finite, non-negative row per day and station, in order."""
    assert list(rows.columns) == ["service_date", "station", "riders"]
    assert list(zip(rows.service_date.dt.date, rows.station)) == [
        (d, s) for d in sorted(days) for s in sorted(CODES)]
    assert (rows.service_date == rows.service_date.dt.normalize()).all()
    assert str(rows.service_date.dtype).startswith("datetime64")
    assert rows.riders.dtype == np.float64
    assert np.isfinite(rows.riders).all() and (rows.riders >= 0).all()


def riders_on(rows, station):
    return rows[rows.station == station].set_index("service_date").riders


# --- Candidates --------------------------------------------------------------


def test_candidates_are_in_tie_break_order():
    weekly = [0, 1, 1, 7]
    got = [(s.kind, s.params) for s in SPECS]
    assert got == [
        ("sarima", {"order": [1, 0, 1], "seasonal_order": weekly, "fourier_k": 2}),
        ("sarima", {"order": [1, 0, 1], "seasonal_order": weekly, "fourier_k": 4}),
        ("sarima", {"order": [0, 1, 1], "seasonal_order": weekly, "fourier_k": 2}),
        ("sarima", {"order": [0, 1, 1], "seasonal_order": weekly, "fourier_k": 4}),
        ("prophet", {"yearly_order": 4, "changepoint_prior_scale": 0.05}),
        ("prophet", {"yearly_order": 8, "changepoint_prior_scale": 0.05})]


def test_a_spec_can_be_rebuilt_from_json_and_does_not_share_the_config():
    for spec in SPECS:
        assert StationSpec(**json.loads(json.dumps(asdict(spec)))) == spec
    cfg = copy.deepcopy(CFG)
    spec = candidates(cfg)[0]
    cfg["candidates"]["sarima"]["order"][0][0] = 9
    cfg["candidates"]["sarima"]["seasonal_order"][3] = 24
    assert spec == SARIMA_SPEC


# --- The forecast ------------------------------------------------------------


def test_daily_sarima_uses_a_weekly_season(history, sarimax_spy):
    forecast_stations(history, DAYS, SARIMA_SPEC, CFG)
    assert sarimax_spy.seasonal_order == (0, 1, 1, 7)
    assert len(sarimax_spy.calls) == 50
    assert {call[2]["order"] for call in sarimax_spy.calls} == {(1, 0, 1)}
    assert {call[2]["seasonal_order"] for call in sarimax_spy.calls} == {(0, 1, 1, 7)}


def test_sarima_fits_log_riders_up_to_the_last_full_day(history, sarimax_spy, all_trips):
    cfg = {**CFG, "history_start": "2025-10-05"}
    forecast_stations(history, DAYS, SARIMA_SPEC, cfg)
    days = days_between(date(2025, 10, 5), LAST_FULL_DAY)
    actual = station_days(all_trips, days)
    for code, (endog, exog, _) in zip(sorted(CODES), sarimax_spy.calls, strict=True):
        assert np.array_equal(endog, np.log1p(actual[actual.station == code].riders))
        assert len(exog) == len(days)


def test_another_season_or_kind_is_refused(small):
    hourly = StationSpec("sarima", {**SARIMA_SPEC.params, "seasonal_order": [0, 1, 1, 24]})
    for spec, message in ((hourly, "7"), (StationSpec("other", {}), "kind")):
        with pytest.raises(ValueError, match=message):
            forecast_stations(small, DAYS, spec, CFG)


def test_fourier_terms_depend_only_on_the_date():
    long = stations._fourier(pd.date_range("2022-01-01", "2026-12-31"), 4)
    short = stations._fourier(pd.date_range("2026-03-01", "2026-12-31"), 4)
    pd.testing.assert_frame_equal(long.loc["2026-03-01":], short, check_exact=True)
    assert list(long.columns) == [f"{f}{k}" for k in (1, 2, 3, 4) for f in ("sin", "cos")]
    # 1461 days is exactly four 365.25-day years.
    assert np.allclose(long.iloc[0], long.iloc[1461], atol=1e-9)
    assert not np.allclose(long.iloc[0], long.iloc[365], atol=1e-3)


@BOTH
def test_forecast_has_one_row_per_day_and_station_and_repeats_exactly(small, first_run, spec):
    got = first_run(spec)
    assert_full(got.rows, DAYS)
    assert got.rows.station.dtype == small.station_days().station.dtype
    for code in BUSY:
        assert (riders_on(got.rows, code) > 100).all()
    assert_same(got, forecast_stations(small, DAYS, spec, CFG))


@BOTH
def test_a_forecast_does_not_depend_on_the_other_days_or_their_order(small, first_run, spec):
    days = [DAYS[9], DAYS[0], LAST_FULL_DAY + timedelta(days=1), DAYS[25]]
    got = forecast_stations(small, days, spec, CFG).rows
    assert_full(got, days)
    every = first_run(spec).rows
    both = [every[every.service_date.dt.date.isin(days)],
            got[got.service_date >= pd.Timestamp(DAYS[0])]]
    pd.testing.assert_frame_equal(*(rows.reset_index(drop=True) for rows in both),
                                  check_exact=True)


@BOTH
def test_one_worker_and_four_workers_match_exactly_and_print_nothing(
        small, first_run, spec, capfd):
    # Workers have none of pytest's log handlers, so they would print what a
    # library logs. capfd also captures their output.
    one = first_run(spec)
    assert_same(one, forecast_stations(small, DAYS, spec, CFG, workers=4))
    assert multiprocessing.active_children() == []
    assert capfd.readouterr() == ("", "")


def scramble_months_after(root, cutoff):
    """Change the riders on the open day and after it, including the rest of the
    cutoff's own month, and delete some of those rows."""
    changed = 0
    for path in sorted((root / "trips").glob("*.parquet")):
        if path.stem < f"{cutoff:%Y-%m}":
            continue
        trips = pd.read_parquet(path)
        late = trips.service_date >= pd.Timestamp(cutoff)
        trips.loc[late, "riders"] = trips.loc[late, "riders"] * 7 + 1000
        dropped = late & (trips.service_hour == 25) & (trips.service_date.dt.day % 2 == 0)
        changed += int(late.sum())
        trips[~dropped].reset_index(drop=True).to_parquet(path, index=False)
    return changed


@BOTH
def test_changing_the_future_does_not_change_the_forecast(root, spec):
    before = forecast_stations(History.until(root, CUTOFF), DAYS, spec, CFG)
    baseline = baseline_stations(History.until(root, CUTOFF), DAYS, 4, CFG)
    later = CUTOFF + timedelta(days=5)
    seen_before = History.until(root, later).station_days()
    # One open day, then October to December: two rows per busy station each day.
    assert scramble_months_after(root, CUTOFF) == 2 * len(BUSY) * (1 + 92)
    seen_after = History.until(root, later).station_days()
    changed = seen_after.service_date[seen_after.riders != seen_before.riders]
    assert changed.min() == pd.Timestamp(CUTOFF)   # the open day really did change
    assert changed.max() > pd.Timestamp(CUTOFF)    # and so did a later month

    assert_same(before, forecast_stations(History.until(root, CUTOFF), DAYS, spec, CFG))
    pd.testing.assert_frame_equal(
        baseline, baseline_stations(History.until(root, CUTOFF), DAYS, 4, CFG),
        check_exact=True)


def test_negative_forecasts_become_zero(small, monkeypatch):
    monkeypatch.setattr(stations, "SARIMAX", lambda *a, **k: SimpleNamespace(
        fit=lambda **kwargs: fake_result(-0.5)))
    rows = forecast_stations(small, DAYS, SARIMA_SPEC, CFG).rows
    assert (rows.riders == 0).all()


# --- Holidays, constant columns and empty stations ---------------------------


def test_exog_has_the_holiday_flags_for_the_right_days(history, sarimax_spy, monkeypatch):
    calls = []
    real = stations.other_holidays
    monkeypatch.setattr(stations, "other_holidays",
                        lambda *args: calls.append(args[:2]) or real(*args))
    forecast_stations(history, DAYS, SARIMA_SPEC, CFG)
    assert len(calls) == 1   # once for all 50 stations, over the fit and the forecast
    exog = np.asarray(sarimax_spy.calls[0][1])
    days = days_between(FIRST, LAST_FULL_DAY)
    assert exog.shape == (len(days), 4 + 2)
    sunday_service = {d for d, flag in zip(days, exog[:, 4]) if flag}
    other = {d for d, flag in zip(days, exog[:, 5]) if flag}
    assert sunday_service == {date(2025, 9, 1), date(2025, 11, 27), date(2025, 12, 25),
                              date(2026, 1, 1), date(2026, 5, 25), date(2026, 7, 4),
                              date(2026, 9, 7)}
    assert other == {date(2025, 10, 13), date(2025, 11, 11), date(2026, 1, 19),
                     date(2026, 2, 16), date(2026, 6, 19), date(2026, 7, 3)}


def test_prophet_uses_plain_flags_and_only_point_forecasts(small, monkeypatch):
    from prophet import Prophet

    made, fitted, predicted = [], [], []

    class Spy(Prophet):
        def __init__(self, **settings):
            made.append(settings)
            super().__init__(**settings)

        def fit(self, df, **settings):
            fitted.append((df.copy(), settings))
            return super().fit(df, **settings)

        def predict(self, df):
            predicted.append((self, df.copy()))
            return super().predict(df)

    monkeypatch.setattr("prophet.Prophet", Spy)
    forecast_stations(small, DAYS, PROPHET_SPEC, CFG)
    assert len(made) == len(fitted) == len(predicted) == len(BUSY)
    assert made[0]["uncertainty_samples"] == 0
    assert made[0]["changepoint_prior_scale"] == 0.05
    assert "seed" in fitted[0][1]
    model, future = predicted[0]
    assert model.seasonalities.keys() == {"weekly", "yearly"}
    assert model.seasonalities["yearly"]["fourier_order"] == 4
    assert {name: r["standardize"] for name, r in model.extra_regressors.items()} == {
        "sunday_service": False, "other_holiday": False}
    history = fitted[0][0]
    assert (history.ds.min(), history.ds.max()) == (
        pd.Timestamp(FIRST), pd.Timestamp(LAST_FULL_DAY))
    # Every day after the last full day, not only the target days.
    assert list(future.ds.dt.date) == days_between(LAST_FULL_DAY + timedelta(days=1), DAYS[-1])
    assert future.ds[future.sunday_service == 1].dt.date.tolist() == [date(2026, 11, 26)]
    assert future.ds[future.other_holiday == 1].dt.date.tolist() == [
        date(2026, 10, 12), date(2026, 11, 11)]


@pytest.fixture(scope="module")
def no_holidays(tmp_path_factory):
    """Up to May 21, 2026. There is no holiday between Presidents' Day (February 16)
    and Memorial Day (May 25)."""
    trips = made_trips(BUSY, date(2026, 2, 1), date(2026, 5, 31))
    return history_of(tmp_path_factory.mktemp("flat"), trips, date(2026, 5, 22))


@BOTH
def test_a_flag_that_never_changes_is_left_out_with_a_warning(no_holidays, spec):
    cfg = {**CFG, "history_start": "2026-02-17"}
    got = forecast_stations(no_holidays, month_days("2026-07"), spec, cfg)
    assert_full(got.rows, month_days("2026-07"))
    for code in BUSY:
        text = " | ".join(got.warnings[code])
        assert "sunday_service" in text and "other_holiday" in text
    assert "sunday_service" not in " | ".join(got.warnings["AN"])


def test_a_flag_that_never_changes_is_left_out_of_the_fit_and_the_forecast(
        no_holidays, monkeypatch):
    seen = {}

    def fake(endog, exog=None, **settings):
        seen["fit"] = exog.shape[1]

        def forecast(steps, exog):
            seen["forecast"] = exog.shape[1]
            return np.full(steps, 1.0)

        return SimpleNamespace(fit=lambda **kwargs: SimpleNamespace(
            mle_retvals={"converged": True}, forecast=forecast))

    monkeypatch.setattr(stations, "SARIMAX", fake)
    forecast_stations(no_holidays, month_days("2026-07"), SARIMA_SPEC,
                      {**CFG, "history_start": "2026-02-17"})
    assert seen == {"fit": 4, "forecast": 4}   # only the Fourier terms are left


@BOTH
def test_a_station_with_no_riders_gets_zero_and_a_warning(first_run, spec):
    got = first_run(spec)
    assert list(got.warnings) == sorted(CODES)
    for code in CODES:
        if code in BUSY:
            assert "no riders" not in str(got.warnings[code])
        else:
            assert (riders_on(got.rows, code) == 0).all()
            assert len(got.warnings[code]) == 1 and "no riders" in got.warnings[code][0]


@BOTH
def test_one_rider_in_the_fit_history_is_enough_for_a_real_fit(tmp_path, spec):
    """EM's only rider is before history_start. MT's only rider is a week before the last
    full day. That's recent enough to keep both models' forecasts above 0, so MT can't
    be mistaken for a station that wasn't fitted."""
    trips = made_trips(["12", "EM", "MT"])
    early = (trips.origin == "EM") & (trips.service_date == pd.Timestamp(FIRST))
    recent = (trips.origin == "MT") & (trips.service_date == pd.Timestamp("2026-09-22"))
    one_rider = (early | recent) & (trips.service_hour == 8)
    # Station 12's rows have no riders. They only keep every date in the files.
    trips["riders"] = one_rider.astype("int64")
    trips = trips[(trips.origin == "12") | one_rider]
    got = forecast_stations(history_of(tmp_path / "one", trips), DAYS, spec,
                            {**CFG, "history_start": "2025-10-01"})
    assert_full(got.rows, DAYS)
    assert (riders_on(got.rows, "MT") > 0).any()
    assert "no riders" not in str(got.warnings["MT"])
    for code in ("12", "EM"):
        assert (riders_on(got.rows, code) == 0).all()
        assert "no riders" in got.warnings[code][0]


def test_an_empty_fit_history_is_refused(small):
    """Otherwise every station would have no riders and get a forecast of 0."""
    with pytest.raises(ValueError, match="history_start"):
        forecast_stations(small, DAYS, SARIMA_SPEC, {**CFG, "history_start": "2026-10-01"})


# --- Warnings and failures ---------------------------------------------------


@pytest.mark.parametrize("action", ["default", "error"])
@BOTH
def test_convergence_warnings_are_kept_even_if_warnings_are_errors(
        small, spec, action, monkeypatch, capfd, caplog):
    monkeypatch.setattr(stations, "SARIMA_MAX_ITERATIONS", 1)
    monkeypatch.setattr(stations, "PROPHET_MAX_ITERATIONS", 2)
    with warnings.catch_warnings(record=True) as leaked:
        warnings.simplefilter(action)
        first = forecast_stations(small, DAYS, spec, CFG)
        assert_same(first, forecast_stations(small, DAYS, spec, CFG))
    assert leaked == [] and caplog.records == [] and capfd.readouterr() == ("", "")
    assert_full(first.rows, DAYS)
    for code in BUSY:
        kept = first.warnings[code]
        assert isinstance(kept, tuple) and all(isinstance(w, str) for w in kept)
        assert len(kept) == len(set(kept))
        assert any("did not converge" in w for w in kept)
        if spec.kind == "sarima":
            assert "ConvergenceWarning" in kept
        assert not any("/" in w for w in kept)   # no file paths


def test_captured_warnings_keep_only_their_type(small, monkeypatch):
    """A library's text could hold ridership or a temporary path. Repeated types are kept
    once, and ResourceWarning is left out because it can appear at any time."""
    def fake(endog, exog=None, **settings):
        warnings.warn(f"{ODD_VALUE} in {ODD_PATH}", RuntimeWarning)
        warnings.warn(f"unclosed file {ODD_PATH}", ResourceWarning)
        warnings.warn(f"another {ODD_VALUE}", RuntimeWarning)
        return SimpleNamespace(fit=lambda **kwargs: fake_result())

    monkeypatch.setattr(stations, "SARIMAX", fake)
    got = forecast_stations(small, DAYS, SARIMA_SPEC, CFG)
    assert {code: got.warnings[code] for code in BUSY} == {
        code: ("RuntimeWarning",) for code in BUSY}
    assert ODD_VALUE not in str(got.warnings) and ODD_PATH not in str(got.warnings)


@pytest.mark.parametrize("converged, algorithm, console, expected", [
    (True, "lbfgs", "Convergence detected", ()),
    (False, "lbfgs", "Line search failed", ("line search",)),
    (True, "lbfgs", "Maximum number of iterations hit", ("iteration limit",)),
    (True, "newton", "", ("Newton",)),
])
def test_prophet_convergence_comes_from_the_fit(tmp_path, converged, algorithm, console,
                                                 expected):
    """It must not depend on log levels, which a worker does not share with its parent."""
    stdout = tmp_path / "stdout.txt"
    stdout.write_text(console)
    fit = SimpleNamespace(converged=converged,
                          metadata=SimpleNamespace(cmdstan_config={"algorithm": algorithm}),
                          runset=SimpleNamespace(stdout_files=[str(stdout)]))
    got = stations._prophet_convergence(fit, fitted_days=400)
    assert len(got) == len(expected)
    assert all(word in text for word, text in zip(expected, got))
    assert not any(str(tmp_path) in text for text in got)


def test_newton_is_normal_for_a_short_history_and_a_flat_series_has_no_fit(tmp_path):
    stdout = tmp_path / "stdout.txt"
    stdout.write_text("")
    fit = SimpleNamespace(converged=True, runset=SimpleNamespace(stdout_files=[str(stdout)]),
                          metadata=SimpleNamespace(cmdstan_config={"algorithm": "newton"}))
    assert stations._prophet_convergence(fit, fitted_days=99) == []
    assert stations._prophet_convergence(None, fitted_days=400) == []


def test_prophet_leaves_no_files_behind(small):
    import cmdstanpy

    def files():   # other tests' fits can leave files here too
        return {p for p in Path(cmdstanpy._TMPDIR).rglob("*") if p.is_file()}

    before = files()
    forecast_stations(small, DAYS, PROPHET_SPEC, CFG)
    assert files() == before


def logger_state():
    names = [None, *stations.LIBRARY_LOGGERS]
    loggers = [logging.getLogger(name) for name in names]
    return [(lg.level, lg.disabled, lg.propagate, list(lg.handlers), list(lg.filters))
            for lg in loggers]


def test_logging_is_put_back_and_other_threads_can_still_log(small, caplog):
    forecast_stations(small, DAYS[:1], PROPHET_SPEC, CFG)   # the first import sets levels
    before = logger_state()
    forecast_stations(small, DAYS[:1], PROPHET_SPEC, CFG)
    assert logger_state() == before
    with stations._quiet_library_logs():
        logger = logging.getLogger("cmdstanpy")
        logger.error("from the fit")
        other = threading.Thread(target=logger.error, args=("from another thread",))
        other.start()
        other.join()
        logging.getLogger("crowding").error("from other code")
    assert [r.getMessage() for r in caplog.records] == ["from another thread",
                                                       "from other code"]
    assert logger_state() == before


def test_a_new_process_prints_nothing_and_warnings_can_be_errors(root):
    """A new process has no log handlers, and this is its first Prophet import."""
    code = (
        "import sys\n"
        "from datetime import date\n"
        "from pathlib import Path\n"
        "from crowding import stations\n"
        "from crowding.contract import load_config, month_days\n"
        "from crowding.source import History\n"
        "cfg = load_config()\n"
        "stations.SARIMA_MAX_ITERATIONS = 1\n"
        "history = History.until(Path(sys.argv[1]), date(2026, 9, 30))\n"
        "for spec in (stations.candidates(cfg)[0], stations.candidates(cfg)[4]):\n"
        "    got = stations.forecast_stations(history, month_days('2026-11'), spec, cfg)\n"
        "    assert 'plotly' not in str(got.warnings)\n"
        "    assert spec.kind == 'prophet' or 'did not converge' in str(got.warnings['12'])\n")
    done = subprocess.run([sys.executable, "-W", "error", "-c", code, str(root)],
                          capture_output=True, text=True, timeout=120)
    assert (done.returncode, done.stdout, done.stderr) == (0, "", "")


def all_text(error):
    """Everything someone could read from an error, including any chained errors."""
    found, todo = ["".join(traceback.format_exception(error))], [error]
    while todo:
        e = todo.pop()
        found += [str(e), repr(e), repr(e.args), repr(vars(e))]
        todo += [linked for linked in (e.__cause__, e.__context__) if linked is not None]
    return "\n".join(found)


def test_fit_failed_survives_pickling():
    error = FitFailed("EM", "ValueError")
    copied = pickle.loads(pickle.dumps(error))
    assert type(copied) is FitFailed
    assert (copied.station, copied.error_type) == ("EM", "ValueError")
    assert str(copied) == str(error) == "station EM: the fit or forecast failed (ValueError)"
    assert pickle.loads(pickle.dumps(FitFailed("MT"))).station == "MT"


@pytest.mark.parametrize("workers", [1, 3])
@pytest.mark.parametrize("spec", BAD_SPECS, ids=lambda s: s.kind)
def test_a_failed_fit_gives_only_the_station_and_error_type(small, spec, workers, capfd):
    with pytest.raises(FitFailed) as caught:
        forecast_stations(small, DAYS, spec, CFG, workers=workers)
    error = caught.value
    for each in (error, pickle.loads(pickle.dumps(error))):
        assert each.__cause__ is None and each.__context__ is None
        assert ODD_VALUE not in all_text(each)
    # "12" is the first BUSY station in code order.
    assert (error.station, error.error_type) == ("12", "ValueError")
    assert str(error) == "station 12: the fit or forecast failed (ValueError)"
    assert multiprocessing.active_children() == []
    assert capfd.readouterr() == ("", "")

    # The library's own error does contain the value.
    inputs = stations._regressors(pd.date_range(FIRST, LAST_FULL_DAY, unit="us"),
                                  DAYS[-1], spec, CFG)
    with pytest.raises(ValueError, match=ODD_VALUE):
        stations._MODELS[spec.kind](np.arange(len(inputs.train), dtype=float), inputs,
                                    spec.params)


def test_notes_and_chained_errors_are_not_kept(small, monkeypatch):
    def fake(endog, exog=None, **settings):
        try:
            raise KeyError(ODD_VALUE)
        except KeyError as cause:
            error = RuntimeError(ODD_VALUE, endog)
            error.add_note(ODD_VALUE)
            raise error from cause

    monkeypatch.setattr(stations, "SARIMAX", fake)
    with pytest.raises(FitFailed) as caught:
        forecast_stations(small, DAYS, SARIMA_SPEC, CFG)
    assert caught.value.__cause__ is None and caught.value.__context__ is None
    assert ODD_VALUE not in all_text(caught.value)
    assert caught.value.error_type == "RuntimeError"


@pytest.mark.parametrize("when", ["fit", "forecast"])
def test_the_first_failed_station_in_code_order_is_reported(history, monkeypatch, when):
    order = sorted(CODES)
    calls = iter(order)

    def fake(endog, exog=None, **settings):
        code = next(calls)

        def step(*args, **kwargs):
            if code in ("EM", "MT"):
                raise KeyError(ODD_VALUE)
            return fake_result()

        if when == "fit":
            return SimpleNamespace(fit=step)
        return SimpleNamespace(fit=lambda **kwargs: SimpleNamespace(
            mle_retvals={"converged": True},
            forecast=lambda n, exog: step().forecast(n, exog)))

    monkeypatch.setattr(stations, "SARIMAX", fake)
    with pytest.raises(FitFailed) as caught:
        forecast_stations(history, DAYS, SARIMA_SPEC, CFG)
    assert ODD_VALUE not in all_text(caught.value)
    assert (caught.value.station, caught.value.error_type) == ("EM", "KeyError")


@pytest.mark.parametrize("value", [np.nan, np.inf, -np.inf, 1000.0])
@pytest.mark.parametrize("action", ["default", "error"])
def test_a_forecast_that_is_not_finite_fails(small, monkeypatch, value, action):
    """1000 is finite, but expm1(1000) overflows."""
    monkeypatch.setattr(stations, "SARIMAX", lambda *a, **k: SimpleNamespace(
        fit=lambda **kwargs: fake_result(value)))
    with warnings.catch_warnings():
        warnings.simplefilter(action)
        with pytest.raises(FitFailed) as caught:
            forecast_stations(small, DAYS, SARIMA_SPEC, CFG)
    assert (caught.value.station, caught.value.error_type) == ("12", "NonFiniteForecast")


# --- Days and workers --------------------------------------------------------


@pytest.mark.parametrize("days", [
    [], [LAST_FULL_DAY], [CUTOFF, LAST_FULL_DAY - timedelta(days=9)],
    [DAYS[0], DAYS[1], DAYS[0]]], ids=["empty", "last full day", "past", "duplicate"])
def test_bad_days_are_refused(small, days):
    with pytest.raises(ValueError):
        forecast_stations(small, days, SARIMA_SPEC, CFG)
    with pytest.raises(ValueError):
        comparable_days_for(small, days, 4, CFG)
    with pytest.raises(ValueError):
        baseline_stations(small, days, 4, CFG)


def test_the_first_day_after_the_last_full_day_is_allowed(small):
    day = LAST_FULL_DAY + timedelta(days=1)
    assert_full(forecast_stations(small, [day], PROPHET_SPEC, CFG).rows, [day])


@pytest.mark.parametrize("workers", [0, -1])
def test_there_must_be_at_least_one_worker(small, workers):
    with pytest.raises(ValueError, match="workers"):
        forecast_stations(small, DAYS, SARIMA_SPEC, CFG, workers=workers)


# --- The baseline ------------------------------------------------------------


def mean_on(trips, station, days):
    rows = station_days(trips, days)
    return rows[rows.station == station].riders.mean()


def test_thanksgiving_baseline_uses_recent_sundays(history, all_trips):
    got = baseline_stations(history, [date(2026, 11, 26)], 4, CFG)
    sundays = [date(2026, 9, 6), date(2026, 9, 13), date(2026, 9, 20), date(2026, 9, 27)]
    assert got.set_index("station").riders["EM"] == mean_on(all_trips, "EM", sundays)


def test_a_month_of_baselines_looks_up_the_other_holidays_once(history, monkeypatch):
    calls = []
    real = stations.other_holidays
    monkeypatch.setattr(stations, "other_holidays",
                        lambda *args: calls.append(args[:2]) or real(*args))
    assert_full(baseline_stations(history, DAYS, 4, CFG), DAYS)
    assert calls == [(FIRST, LAST_FULL_DAY)]


def test_comparable_days_skip_both_kinds_of_holiday(history):
    mondays = [date(2026, 8, 24), date(2026, 8, 31), date(2026, 9, 14), date(2026, 9, 21),
               date(2026, 9, 28)]   # September 7 is Labor Day
    assert comparable_days(history, date(2026, 11, 2), 5, CFG) == mondays
    # October 12 is another holiday, so it uses its normal weekday: Monday.
    assert comparable_days(history, date(2026, 10, 12), 5, CFG) == mondays
    fridays = comparable_days(history, date(2026, 11, 6), 14, CFG)
    assert date(2026, 7, 3) not in fridays and fridays[0] == date(2026, 6, 12)   # 19 June too
    assert fridays[-1] == date(2026, 9, 25)


def test_comparable_days_for_many_days_match_one_day_at_a_time(history, monkeypatch):
    # Shuffled, with days from November to January, so it has both kinds of holiday.
    days = [*DAYS[::-1], *month_days("2027-01"), *month_days("2026-12")]
    want = {day: comparable_days(history, day, 4, CFG) for day in days}
    assert want[date(2026, 11, 26)] == want[date(2026, 11, 29)]   # Thanksgiving uses Sundays
    calls = []
    real = stations.other_holidays
    monkeypatch.setattr(stations, "other_holidays",
                        lambda *args: calls.append(args[:2]) or real(*args))
    assert comparable_days_for(history, days, 4, CFG) == want
    assert calls == [(FIRST, LAST_FULL_DAY)]


def test_the_last_full_day_can_be_comparable_but_the_open_day_cannot(history):
    assert LAST_FULL_DAY.weekday() == 1 and CUTOFF.weekday() == 2
    assert comparable_days(history, date(2026, 11, 3), 1, CFG) == [LAST_FULL_DAY]
    assert comparable_days(history, date(2026, 11, 4), 1, CFG) == [date(2026, 9, 23)]


def test_too_few_comparable_days_are_refused(history):
    # From September 1, 2025 to September 29, 2026 there are 57 Tuesdays. One is a holiday:
    # November 11, 2025.
    tuesday = date(2026, 11, 3)
    got = comparable_days(history, tuesday, 56, CFG)
    assert got[0] == date(2025, 9, 2) and got == sorted(got) and len(set(got)) == 56
    for n in (57, 0):
        with pytest.raises(ValueError):
            comparable_days(history, tuesday, n, CFG)
        with pytest.raises(ValueError):
            comparable_days_for(history, [tuesday], n, CFG)
        with pytest.raises(ValueError):
            baseline_stations(history, [tuesday], n, CFG)
    with pytest.raises(ValueError):
        comparable_days(history, LAST_FULL_DAY, 4, CFG)


def test_the_baseline_has_full_rows_and_counts_days_with_no_riders(tmp_path, quiet_trips):
    """EM has no riders on September 22, 2026, the Tuesday before the last full day."""
    closed = (quiet_trips.origin == "EM") & (
        quiet_trips.service_date == pd.Timestamp("2026-09-22"))
    trips = quiet_trips[~closed]
    days = [date(2026, 11, 26), date(2026, 11, 3), date(2026, 11, 11)]
    got = baseline_stations(history_of(tmp_path / "closed", trips), days, 2, CFG)
    assert_full(got, days)
    em = riders_on(got, "EM")
    open_day = station_days(trips, [LAST_FULL_DAY])
    assert em["2026-11-03"] == open_day[open_day.station == "EM"].riders.item() / 2
    # November 11 is a holiday on a Wednesday, so it uses Wednesdays.
    assert em["2026-11-11"] == mean_on(trips, "EM", [date(2026, 9, 16), date(2026, 9, 23)])
    assert (riders_on(got, "AN") == 0).all()
