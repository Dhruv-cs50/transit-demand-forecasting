/* Page section components for the senior project site. */

const { useState, useEffect, useRef, useMemo } = React;

/* ── icon set (inline SVG) ─────────────────────────────────────── */
const I = {
  bus: (p) => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M8 6v6"/><path d="M16 6v6"/><path d="M2 12h20"/><path d="M18 18h2a1 1 0 0 0 1-1V8a4 4 0 0 0-4-4H7a4 4 0 0 0-4 4v9a1 1 0 0 0 1 1h2"/><circle cx="7" cy="18" r="2"/><circle cx="17" cy="18" r="2"/></svg>,
  flask: (p) => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M9 2v6L4.5 17a3 3 0 0 0 2.6 4.5h9.8A3 3 0 0 0 19.5 17L15 8V2"/><path d="M8 2h8"/><path d="M7 14h10"/></svg>,
  database: (p) => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v6c0 1.7 4 3 9 3s9-1.3 9-3V5"/><path d="M3 11v6c0 1.7 4 3 9 3s9-1.3 9-3v-6"/></svg>,
  brain: (p) => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M12 5a3 3 0 1 0-5.9-.5A3 3 0 0 0 4 8a3 3 0 0 0 .5 5A3 3 0 0 0 6 18a3 3 0 0 0 6 0V5Z"/><path d="M12 5a3 3 0 1 1 5.9-.5A3 3 0 0 1 20 8a3 3 0 0 1-.5 5A3 3 0 0 1 18 18a3 3 0 0 1-6 0"/></svg>,
  chart: (p) => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M3 3v18h18"/><path d="M7 15l4-4 4 3 5-7"/></svg>,
  shield: (p) => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M12 2 4 5v6c0 5 3.5 9.7 8 11 4.5-1.3 8-6 8-11V5l-8-3Z"/></svg>,
  target: (p) => <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><circle cx="12" cy="12" r="10"/><circle cx="12" cy="12" r="6"/><circle cx="12" cy="12" r="2"/></svg>,
  arrowR: (p) => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M5 12h14"/><path d="m13 5 7 7-7 7"/></svg>,
  arrowOut: (p) => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M7 17 17 7"/><path d="M7 7h10v10"/></svg>,
  github: (p) => <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" {...p}><path d="M12 .5C5.7.5.5 5.7.5 12a11.5 11.5 0 0 0 7.86 10.94c.58.1.79-.25.79-.56v-2c-3.2.7-3.88-1.36-3.88-1.36-.52-1.32-1.27-1.67-1.27-1.67-1.04-.71.08-.7.08-.7 1.15.08 1.76 1.18 1.76 1.18 1.02 1.75 2.69 1.24 3.34.95.1-.74.4-1.24.72-1.53-2.55-.29-5.23-1.27-5.23-5.66 0-1.25.45-2.27 1.18-3.07-.12-.29-.51-1.46.11-3.04 0 0 .96-.31 3.15 1.17a10.97 10.97 0 0 1 5.74 0c2.19-1.48 3.15-1.17 3.15-1.17.62 1.58.23 2.75.11 3.04.73.8 1.18 1.82 1.18 3.07 0 4.4-2.69 5.36-5.25 5.65.41.36.78 1.06.78 2.15v3.18c0 .31.2.67.8.56A11.5 11.5 0 0 0 23.5 12C23.5 5.7 18.3.5 12 .5Z"/></svg>,
  sun: (p) => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M4.93 19.07l1.41-1.41M17.66 6.34l1.41-1.41"/></svg>,
  moon: (p) => <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" {...p}><path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8Z"/></svg>,
  play: (p) => <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="none" {...p}><path d="M6 4l14 8-14 8z"/></svg>,
  pause: (p) => <svg width="14" height="14" viewBox="0 0 24 24" fill="currentColor" stroke="none" {...p}><rect x="6" y="4" width="4" height="16"/><rect x="14" y="4" width="4" height="16"/></svg>,
};

/* ── Reveal-on-scroll wrapper ─────────────────────────────────── */
// `in` is kept in state, not added with classList: a className prop that
// changes after mount (e.g. a row's current-step or open class) would
// otherwise overwrite it and hide the element again.
const Reveal = ({ as: Tag = 'div', className = '', children, delay, ...rest }) => {
  const ref = useRef(null);
  const [shown, setShown] = useState(false);
  useEffect(() => {
    const el = ref.current; if (!el) return;
    const io = new IntersectionObserver(([e]) => { if (e.isIntersecting) { setShown(true); io.disconnect(); } }, { threshold: 0.12 });
    io.observe(el); return () => io.disconnect();
  }, []);
  return <Tag ref={ref} className={`reveal ${delay?`d${delay}`:''} ${className}${shown ? ' in' : ''}`} {...rest}>{children}</Tag>;
};

/* ── Nav ───────────────────────────────────────────────────────── */
const Nav = ({ dark, onToggleDark }) => {
  const links = [
    ['overview','Overview'], ['method','Method'], ['data','Data'],
    ['results','Results'], ['demo','Demo'], ['recs','Recommendations'], ['caltrain','Caltrain'], ['eda','EDA'], ['about','About']
  ];
  const extLinks = [
    { href:'transit-demo.html?v=28', label:'Map Demo ↗' },
    { href:'api-demo.html?v=28',     label:'API Playground ↗' },
  ];
  const [active, setActive] = useState('overview');
  useEffect(() => {
    const ids = links.map(([id])=>id);
    const onScroll = () => {
      let cur = ids[0];
      for (const id of ids) {
        const el = document.getElementById(id); if (!el) continue;
        if (el.getBoundingClientRect().top < window.innerHeight * 0.4) cur = id;
      }
      setActive(cur);
    };
    onScroll();
    window.addEventListener('scroll', onScroll, { passive: true });
    return () => window.removeEventListener('scroll', onScroll);
  }, []);
  return (
    <nav className="nav" aria-label="Section navigation">
      <div className="brand">
        <span className="dot" />
        <b>TransitForecast</b>
      </div>
      {links.map(([id,label]) => (
        <a key={id} className={`lnk ${active===id?'active':''}`} href={`#${id}`}>{label}</a>
      ))}
      {extLinks.map(l => (
        <a key={l.href} className="lnk" href={l.href} target="_blank" rel="noopener noreferrer">{l.label}</a>
      ))}
      <button className="toggle" onClick={onToggleDark} aria-label="Toggle dark mode">
        {dark ? <I.sun /> : <I.moon />} {dark ? 'Light' : 'Dark'}
      </button>
    </nav>
  );
};

/* ── Hero ──────────────────────────────────────────────────────── */
const Hero = () => {
  const hs = headlineStats(useSiteData('model_comparison.json'), useSiteData('forecasts.json'));
  return (
  <section id="overview">
    <div className="wrap hero-grid">
      <Reveal>
        <div className="eyebrow"><span className="pip" /> CS 163 · Senior Project · Fall 2026</div>
        <div style={{ height: 22 }} />
        <h1 className="hero-title">
          Forecasting <em>public transit ridership</em>, station by station, month by month.
        </h1>
        <div style={{ height: 20 }} />
        <p className="lede">
          A machine‑learning pipeline that forecasts monthly ridership at all 50 BART stations,
          six months ahead, built to support service planning decisions. Seven methods are compared
          on the same test window. Four are on this site: SARIMA, Prophet, a seasonal‑naïve baseline
          and Chronos‑1 (chronos-t5-small), a pretrained time‑series foundation model run zero‑shot;
          the report adds a pooled regression, ETS and persistence. On a clean test, SARIMA
          ({CLEAN_2026.sarima} WAPE) is the lowest single method on Jan–Jun 2026, but tied
          with the pooled regression ({CLEAN_2026.pooled}, p = {CLEAN_2026.p}). None of the ranked
          models uses weather or event data.
        </p>
        <div style={{ height: 28 }} />
        <div className="flex gap-md" style={{ flexWrap:'wrap' }}>
          <a href="#demo" className="btn btn-primary">Try the map demo <I.arrowR /></a>
          <a href="#results" className="btn btn-secondary">See results</a>
        </div>
        <div style={{ height: 28 }} />
        <div className="hero-meta">
          <span className="meta-chip"><b>Author</b> · Dhruv Punit Shah</span>
          <span className="meta-chip"><b>Department</b> · Computer Science, SJSU</span>
        </div>
      </Reveal>
      <Reveal delay="2">
        <div className="hero-art">
          <HeroOrbit />
          <div className="float-card" style={{ top: '6%', left: '-4%' }}>
            <div className="mono" style={{ fontSize: 11, color:'var(--ink-muted)' }}>ALL 50 STATIONS</div>
            <div style={{ display:'flex', alignItems:'baseline', gap:8 }}>
              <div className="mono" style={{ fontSize: 22, fontWeight:600, color:'var(--accent)' }}>{hs ? fmtPct(hs.best.WAPE_pct) : '—'}</div>
              <div style={{ fontSize: 12, color:'var(--ink-muted)' }}>WAPE · {lowestOfSeven(hs) ? 'lowest of seven' : 'best site model'}</div>
            </div>
            <div style={{ fontSize: 11, color:'var(--ink-soft)' }}>{hs ? `${shortModel(hs.best.model)} · ${holdoutLabel(hs)}` : '—'}</div>
          </div>
          <div className="float-card b" style={{ bottom:'4%', right:'-4%' }}>
            <div className="mono" style={{ fontSize: 11, color:'var(--ink-muted)' }}>MODEL · {hs ? shortModel(hs.best.model).toUpperCase() : '—'}</div>
            <div className="mono" style={{ fontSize: 13, fontWeight:600 }}>MAE {hs ? fmtInt(hs.best.MAE) : '—'}</div>
            <div style={{ fontSize: 11, color:'var(--ink-soft)' }}>6-mo horizon · 50 BART stations</div>
          </div>
        </div>
      </Reveal>
    </div>
  </section>
  );
};

/* ── At-a-glance metrics ───────────────────────────────────────── */
/* One tile: hover (mouse) or keyboard focus previews "how this is computed";
   a click or tap pins it; Escape closes it (usePeek, interactions.jsx). */
const StatTile = ({ m, i }) => {
  const pk = usePeek();
  const id = useUid('tile-why');
  return (
    <Reveal delay={i+1} className={`card metric${pk.open ? ' open' : ''}`} {...pk.bind}>
      <div className="icon">{m.ic}</div>
      <div className="num">{m.num}<span className="unit">{m.unit}</span></div>
      <div className="lbl">{m.lbl}</div>
      <span className={`delta ${m.dn?'dn':''}`}>{m.dn ? '↓' : '↑'} {m.delta}</span>
      <button type="button" className="metric-why" aria-expanded={pk.open} aria-controls={id} onClick={pk.toggle}>
        {pk.pinned ? 'Close' : 'How is this computed?'}
      </button>
      <div className="metric-explain" id={id} role="note">
        <p>{m.why}</p>
        <a className="ev-link" href={m.href}>{m.hrefLabel} <I.arrowR /></a>
      </div>
    </Reveal>
  );
};

const AtAGlance = () => {
  const cmpRes = useSiteData('model_comparison.json');
  const fcRes = useSiteData('forecasts.json');
  const hs = headlineStats(cmpRes, fcRes);
  // Explainer figures, all from the exports: the scored window and its
  // station count (comparisonSplit), its month count (monthSpan of the scored
  // forecasts), station-months per model (hs.n), coverage range (hs.covLo/Hi).
  const split = comparisonSplit(fcRes, cmpRes);
  const span = split && split.window ? monthSpan(siteRows(fcRes)) : null;
  const wapeWhy = hs
    ? `WAPE = total absolute error ÷ total actual riders, over every forecast on the ${holdoutLabel(hs)}`
      + (split && split.stations && span && hs.n != null ? `: ${split.stations} stations × ${span.count} months = ${fmtInt(hs.n)} forecasts.` : '.')
      + ` Seven methods are compared on this window: the four on this site and the report's pooled regression (${REPORT_BASELINES.pooled.test.wape}), ETS (${REPORT_BASELINES.ets.test.wape}) and persistence (${PERSISTENCE_TEST_WAPE.toFixed(2)}%).`
      + ' No point-forecast setting was tuned on this window, but SARIMA was chosen as the deployed model after it was scored.'
    : 'Loading the model comparison…';
  const wf = widthFactor(hs && hs.sarima);
  const covWhy = (hs && hs.covLo != null
    ? `Each forecast carries a P10, P50 and P90. On the ${holdoutLabel(hs)}, the share of station-months inside each model's published P10–P90 band runs from ${Math.round(hs.covLo)}% to ${Math.round(hs.covHi)}% across the models, against the 80% it aims for.`
    : 'Each forecast carries a P10, P50 and P90.')
    + (wf ? ` ${widthFactorSentence(wf)}` : '');
  const items = [
    { ic: <I.target />, num: hs ? hs.best.WAPE_pct.toFixed(1) : '—', unit:'% WAPE',
      lbl: hs ? `${shortModel(hs.best.model)}, ${lowestOfSeven(hs) ? 'lowest of seven' : 'best of the four site models'}${hs.prophet && hs.prophet !== hs.best ? ` — vs ${fmtPct(hs.prophet.WAPE_pct)} Prophet` : ''}` : 'Lowest WAPE',
      delta: hs ? `${holdoutLabel(hs)}${hs.n != null ? ` · ${fmtInt(hs.n)} station-months` : ''}` : 'loading…',
      why: wapeWhy, href:'#bench', hrefLabel:'See the benchmark table' },
    { ic: <I.chart />, num: '50', unit:' stations', lbl:'Full BART network covered', delta:'Entry-station boardings',
      why: 'Every BART station gets its own forecast of monthly Total Trips boardings at that entry station; no station is excluded.',
      href:'#bart-data', hrefLabel:'See per-station outputs' },
    { ic: <I.database />, num: '3,000', unit:' records', lbl:'Station-month ridership records', delta:'2019 + 2022–2025 BART OD',
      why: "50 stations × 60 months (2019 and 2022–2025) = 3,000 station-months. BART published no ridership reports for 2020–21, so those months are not in the store.",
      href:'#data', hrefLabel:'See the dataset' },
    { ic: <I.bus />, num: '3', unit:' quantiles', lbl:'P10 / P50 / P90 per station',
      delta: wf ? `SARIMA band: ${wf.validation.toFixed(1)}% on Jan–Jun 2026 (one window)` : 'Coverage by model below', dn: !wf,
      why: covWhy, href:'#why-sarima', hrefLabel:'See coverage by model' },
  ];
  return (
    <section id="overview-metrics" style={{ padding:'40px 0 80px', borderTop:'none' }}>
      <div className="wrap">
        <div className="metrics">
          {items.map((m,i) => <StatTile key={i} m={m} i={i} />)}
        </div>
      </div>
    </section>
  );
};

/* ── Methodology: five rows, each a rail (step, title, tools) + a short body ── */
const Method = () => {
  const hs = headlineStats(useSiteData('model_comparison.json'), useSiteData('forecasts.json'));
  const wf = widthFactor(hs && hs.sarima);
  const hy = halfYearFigures(backtestStats(useSiteJson('backtest_windows.json')));
  const halfYears = hy.rows.map(h => h.wape).join(' / ');
  const hyWord = ['', 'one', 'two', 'three', 'four', 'five'][hy.rows.length] || String(hy.rows.length);
  const flow = ['Cloud Scheduler (daily)', 'Cloud Run job', 'Cloud Storage', '10-check publish gate', 'Published feature store'];
  const steps = [
    { ic: <I.database />, n:'01', t:'Data ingestion', tools:['BART reports','Open-Meteo','Cloud Run job','Cloud Storage','Parquet'],
      head:'Monthly BART ridership, joined with weather and a Sharks schedule.',
      bullets:[
        "Ridership: BART's public ridership reports (bart.gov workbooks, 2019 + 2022–2025; none published for 2020–21), downloaded by hand because bart.gov blocks automated downloads.",
        'Open-Meteo weather, aggregated to months, covers every month in the store. The Sharks home-game schedule starts in September 2019, so January–August 2019 have no game data and are stored as unknown.',
      ],
      flow,
      details:'A daily Cloud Run job, triggered by Cloud Scheduler, fetches the weather and the schedule into Cloud Storage and rebuilds the station-month feature store (Parquet) from the files in the bucket. It publishes the store only if all 10 checks pass — among them that ridership matches the committed store exactly and that the SARIMA backtest reproduces its published score.' },
    { ic: <I.flask />, n:'02', t:'Feature engineering', tools:['pandas'],
      head:'Built, but no ranked model reads these features.',
      bullets:[
        'Lag and rolling-mean features, calendar flags, monthly weather summaries and Sharks game-day indicators.',
        'SARIMA and the seasonal-naive baseline are univariate, Prophet uses only a US federal holiday calendar, and the Chronos-1 checkpoint cannot accept covariates.',
        'A separate experiment that adds the covariates to SARIMA does not improve it.',
      ],
      details:'The weather and game data reach December 2025, the test window included. That weather is observed, so for the test window it is hindsight, not a forecast.' },
    { ic: <I.brain />, n:'03', t:'Modeling', tools:['Chronos-1','Prophet','SARIMA','Seasonal naive'],
      head: hs ? `${shortModel(hs.best.model)} has the lowest WAPE of the ${lowestOfSeven(hs) ? 'seven methods compared' : 'four site models'}: ${fmtPct(hs.best.WAPE_pct)} on the ${holdoutLabel(hs)}. At station level it ties the report's pooled regression, and with ${CLEAN_2026.sarima} it is the lowest single method on Jan–Jun 2026, but still tied with pooled (${CLEAN_2026.pooled}, p = ${CLEAN_2026.p}).` : 'Seven methods compared on one test window.',
      bullets:[
        'Chronos-1 (amazon/chronos-t5-small), applied zero-shot.',
        'SARIMA, Prophet and a seasonal-naive baseline.',
      ] },
    { ic: <I.shield />, n:'04', t:'Validation', tools:['WAPE','MAE'],
      head:'Temporal train/val/test splits — no random shuffling.',
      bullets:[
        'Scored with WAPE, MAE and P10/P90 interval coverage across all 50 BART stations.',
        'No point-forecast setting was tuned on the test window, but SARIMA was chosen as the deployed model after it was scored, and interval methods were revised after three looks at it, so its coverage figures are not clean holdout numbers.'
          + (wf ? ` ${widthFactorSentence(wf)}` : ''),
        `The same SARIMA scored ${halfYears}% WAPE on ${hyWord} half-year holdouts (${hy.rows.map(h => h.window).join(', ')}); the headline figure is ${hy.latestBest ? 'the best' : 'not the best'} of the ${hyWord}.`,
      ],
      details: hy.fromReview ? 'The two earlier half-year figures come from the project review of 2026-10-28 (docs/review-2026-10-28.md), not from the exported site data.' : 'The half-year figures come from backtest_windows.json, which runs every model on each of the holdout windows.' },
    { ic: <I.chart />, n:'05', t:'Deployment', tools:['FastAPI','Cloud Run','React','JSON'],
      head:'A Cloud Run API for live forecasts; a static site for everything else.',
      bullets:[
        'A FastAPI service on Google Cloud Run (P10/P50/P90 per station) fits SARIMA on request from the latest published feature store. Its /health names the store it read.',
        'The website itself is static. It reads JSON exported from the benchmark run on the store committed in the repo (forecasts, actuals, station levels, the model comparison), so the leaderboard and charts do not move with the cloud store.',
      ] },
  ];
  // Pipeline stages each step names in its own copy (S11-06): step 01's tool
  // tags are "Cloud Run job" and "Cloud Storage"; step 05 fits SARIMA from the
  // latest "published feature store". Steps 02–04 name no stage.
  const STEP_STAGES = { '01': ['Cloud Run job', 'Cloud Storage'], '05': ['Published feature store'] };

  // Scroll-spy: of the steps inside a band from just under the fixed nav to a
  // quarter of the way down the screen, the topmost is current. A rail jump
  // (scroll-margin-top 96px) lands its step at the top of that band.
  const [cur, setCur] = useState('01');
  const [peek, setPeek] = useState(null);  // step hovered or focused
  useEffect(() => {
    const els = steps.map(s => document.getElementById(`mth-${s.n}`)).filter(Boolean);
    if (!els.length || typeof IntersectionObserver === 'undefined') return;
    const inBand = new Set();
    const io = new IntersectionObserver(entries => {
      entries.forEach(e => { if (e.isIntersecting) inBand.add(e.target.id); else inBand.delete(e.target.id); });
      const top = els.find(el => inBand.has(el.id));
      if (top) setCur(top.id.slice(4));
    }, { rootMargin: '-100px 0px -75% 0px' });
    els.forEach(el => io.observe(el));
    return () => io.disconnect();
  }, []);
  const lit = STEP_STAGES[peek || cur] || [];
  const stepBind = n => ({
    onPointerEnter: e => { if (e.pointerType === 'mouse') setPeek(n); },
    onPointerLeave: e => { if (e.pointerType === 'mouse') setPeek(p => (p === n ? null : p)); },
    onFocus: () => setPeek(n),
    onBlur: e => { if (!e.currentTarget.contains(e.relatedTarget)) setPeek(p => (p === n ? null : p)); },
  });
  return (
    <section id="method">
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Methodology</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>Five steps from BART's monthly ridership reports to a per‑station forecast.</h2>
            <p className="lede" style={{ maxWidth:'60ch' }}>The leaderboard comes from one seeded benchmark run (models/baselines/benchmarks.py) on the rebuilt feature store; two consecutive runs gave bit‑identical leaderboards.</p>
          </div></Reveal>
        </div>
        <div className="mth-layout">
        <nav className="mth-rail-nav" aria-label="Method steps">
          <ol>
            {steps.map(s => (
              <li key={s.n}>
                <a href={`#mth-${s.n}`} aria-current={cur === s.n ? 'step' : undefined} {...stepBind(s.n)}>
                  <span className="n">{s.n}</span><span>{s.t}</span>
                </a>
              </li>
            ))}
          </ol>
          <div className="mth-rail-pipe">
            <div className="t" id="mth-pipe-t">Cloud ingest pipeline</div>
            <ol aria-labelledby="mth-pipe-t">
              {flow.map(f => <li key={f} className={lit.includes(f) ? 'lit' : ''}>{f}</li>)}
            </ol>
          </div>
        </nav>
        <div className="mth">
          {steps.map((s,i) => (
            <Reveal key={i} id={`mth-${s.n}`} delay={Math.min(i+1,4)} className={`card mth-row${cur === s.n ? ' cur' : ''}`} {...stepBind(s.n)}>
              <div className="mth-rail">
                <div className="mth-id">
                  <div className="ico">{s.ic}</div>
                  <div>
                    <div className="num">PHASE {s.n}</div>
                    <h4>{s.t}</h4>
                  </div>
                </div>
                <div className="tools">{s.tools.map(t => <span key={t} className="tag">{t}</span>)}</div>
              </div>
              <div className="mth-body">
                <p className="mth-head">{s.head}</p>
                <ul>{s.bullets.map((b,j) => <li key={j}>{b}</li>)}</ul>
                {s.flow && (
                  <div className="mth-flow" aria-label="Cloud ingest pipeline">
                    {s.flow.map((f,j) => <React.Fragment key={f}>{j > 0 && <span className="arr" aria-hidden="true">→</span>}<span className={`node${lit.includes(f) ? ' lit' : ''}`}>{f}</span></React.Fragment>)}
                  </div>
                )}
                {s.details && <Disclosure className="mth-more" label="Details" openLabel="Hide details"><p>{s.details}</p></Disclosure>}
              </div>
            </Reveal>
          ))}
        </div>
        </div>
      </div>
    </section>
  );
};

/* ── Dataset ───────────────────────────────────────────────────── */
const Dataset = () => {
  // Split sizes: test = model_comparison.json's n_predictions, validation = the
  // backtest's Jan–Jun 2025 (2025-H1) n, which scores the same months; train
  // keeps the copy's 1,800. Each falls back to the copy's figure. Month counts
  // come from the split dates.
  const hs = headlineStats(useSiteData('model_comparison.json'), null);
  const bt = backtestStats(useSiteJson('backtest_windows.json'));
  const valN = bt && !bt.failed && bt.byWin['2025-H1'] && bt.byWin['2025-H1'].sarima ? bt.byWin['2025-H1'].sarima.n : null;
  // Inclusive month count between two 'YYYY-MM' split bounds.
  const nMonths = (a, b) => { const [ya, ma] = a.split('-').map(Number), [yb, mb] = b.split('-').map(Number); return (yb - ya) * 12 + (mb - ma) + 1; };
  const splits = [
    { nm:'Train (Jan 2022–Dec 2024)', v:1800, w:0.75, key:'Train', range:'Jan 2022 – Dec 2024', months:nMonths('2022-01', '2024-12') },
    { nm:'Validation (Jan–Jun 2025)', v:valN || 300, w:0.125, key:'Validation', range:'Jan – Jun 2025', months:nMonths('2025-01', '2025-06') },
    { nm:'Test (Jul–Dec 2025)', v:(hs && hs.n) || 300, w:0.125, key:'Test', range:'Jul – Dec 2025', months:nMonths('2025-07', '2025-12') },
  ];
  // Hovered (mouse) or keyboard-focused split previews; a click or tap picks one.
  const [hov, setHov] = useState(null);
  const [kbd, setKbd] = useState(null);
  const [sel, setSel] = useState(null);
  const shown = hov != null ? hov : kbd != null ? kbd : sel;
  const sp = shown != null ? splits[shown] : null;
  const perStation = sp && sp.v % sp.months === 0 ? sp.v / sp.months : null;
  // Columns of feature_store_enriched.parquet. p = external data: weather for
  // every store month, Sharks games from Sep 2019 (data/MANIFEST.md).
  const features = [
    {n:'Lagged ridership (1, 2, 3, 6, 12 months back)'}, {n:'Rolling mean (3, 12 months)'}, {n:'Rolling std (3 months)'},
    {n:'Month-of-year'}, {n:'Temperature (°F)', p:true}, {n:'Precipitation (mm)', p:true},
    {n:'Wind speed (mph)', p:true}, {n:'Sharks game day', p:true},
  ];
  return (
    <section id="data">
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Dataset</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>BART OD · 3,000 station‑months across 50 stations.</h2>
            <p className="lede" style={{ maxWidth:'60ch' }}>Monthly origin-destination ridership from BART's public ridership reports (bart.gov, downloaded by hand), joined with Open-Meteo weather and a San Jose Sharks home-game schedule (weather for every month, the schedule from September 2019; no ranked model uses them). Splits are strictly temporal — never random — so the test set genuinely simulates deployment six months ahead.</p>
          </div></Reveal>
        </div>
        <div className="ds-grid">
          <Reveal className="card ds-card" style={{ gridColumn:'1 / -1' }}>
            <h3>Temporal splits <span className="text-muted mono" style={{ fontSize: 12, fontWeight:400 }}>· station-months per split · n = 2,400</span></h3>
            <div className="flex flex-col gap-md">
              {splits.map((s, i) => (
                <button key={s.nm} type="button" className={`bar-row${shown === i ? ' on' : ''}`}
                  aria-pressed={sel === i} aria-describedby="split-detail"
                  onPointerEnter={e => { if (e.pointerType === 'mouse') setHov(i); }}
                  onPointerLeave={e => { if (e.pointerType === 'mouse') setHov(h => (h === i ? null : h)); }}
                  onFocus={e => { let fv = true; try { fv = e.target.matches(':focus-visible'); } catch (_) {} if (fv) setKbd(i); }}
                  onBlur={() => setKbd(k => (k === i ? null : k))}
                  onClick={() => setSel(v => (v === i ? null : i))}>
                  <span className="nm">{s.nm}</span>
                  <span className="bar"><i style={{ '--w': s.w }} /></span>
                  <span className="v">{s.v.toLocaleString('en-US')}</span>
                </button>
              ))}
            </div>
            <div className="split-detail" id="split-detail" aria-live="polite">
              {sp
                ? <><b>{sp.key}</b> · {sp.range} · {sp.months} months{perStation ? ` × ${perStation} stations` : ''} = <b>{sp.v.toLocaleString('en-US')}</b> station-months</>
                : 'Hover over, tap or focus a bar for its date range and size.'}
            </div>
            <div className="divider" />
            <p className="text-muted" style={{ fontSize: 13 }}>
              Forecast horizon covers the 6-month test period. No future leakage: every model is fit only on data before the test window. All 50 BART stations are included; Embarcadero has the highest volume.
            </p>
          </Reveal>
        </div>
        <div style={{ height: 24 }} />
        <Reveal className="card" style={{ padding: 28 }}>
          <h3 style={{ display:'flex', alignItems:'center', gap:10, marginBottom: 18 }}>
            <I.flask /> Feature catalog <span className="text-muted mono" style={{ fontSize: 12, fontWeight:400 }}>· feature store columns</span>
          </h3>
          <div className="pills">
            {features.map(f => (
              <span key={f.n} className={`pill ${f.p?'p':''}`}>{f.p && <span className="d" />}{f.n}</span>
            ))}
          </div>
          <div className="divider" />
          <p className="text-muted" style={{ fontSize: 13 }}>
            <span className="mono" style={{ color:'var(--ink)' }}>●</span> external data: weather for every month in the store; Sharks games from September 2019, so January–August 2019 is stored as unknown, not as months without a game. Lags and rolling windows count calendar months; a lag that lands in 2020–21 is empty; a rolling window uses only the months in it that have data, and is empty when too few do. No ranked model reads any of these columns. A separate, pre-registered experiment that added weather and Sharks games to SARIMA found no improvement (docs/covariate-experiment.md).
          </p>
        </Reveal>
      </div>
    </section>
  );
};

/* ── Which P10/P90 band forecasts.json carries ─────────────────────
   Read from the records' interval_method (the leaderboard's Interval_method
   label); exports written before the label existed carry the model's own
   band. A split-conformal band's quantile is fit on the validation split,
   Jan–Jun 2025 (configs/model.yaml train_end..val_end, the saved
   calibrator's window). That window is not in the export, so it is named
   here, and only shown under the split-conformal label. A bias-shifted band
   (Sprint 6) is fit on forecasts from every monthly origin first_origin ..
   val_end − 1 month (configs/model.yaml), scored on actuals through val_end;
   BAND_POOL_WINDOW names those origins, shown only under its label. */
const BAND_FIT_WINDOW = 'Jan–Jun 2025';
const BAND_POOL_WINDOW = 'Dec 2023 – May 2025';
const BAND_FIT_END = 'Jun 2025';  // val_end: calibrators are fit on data through this month
/* SARIMA's published band: its own band narrowed by one width factor k
   (docs/sarima-calibration-2026.md, evaluation/sarima_width_factor.py). The
   label carries k and the Jan–Jun 2026 validation coverage, so the page reads
   both from the data. Returns {k, validation} or null. */
const WIDTH_FACTOR_RE = /^width factor k = ([0-9.]+) on the model's own band, fitted on 2024-H2 to 2025-H2, validated on Jan-Jun 2026: ([0-9.]+)%$/;
const parseWidthFactor = label => {
  const m = typeof label === 'string' ? WIDTH_FACTOR_RE.exec(label) : null;
  return m ? { k: parseFloat(m[1]), validation: parseFloat(m[2]) } : null;
};
const widthFactor = row => (row ? parseWidthFactor(row.Interval_method) : null);
/* In-sample coverage of the k-narrowed band on Jul–Dec 2024, the lowest of
   the three windows k was fitted on (docs/sarima_calibration_2026.json,
   "reading"; report §3.4). Not in the website export, so it is named here. */
const WIDTH_FACTOR_2024H2_COV = '64.7';
const widthFactorSentence = wf =>
  `SARIMA's published band is its own band narrowed by a width factor k = ${wf.k.toFixed(2)}, chosen to cover 80% of the three half-year windows pooled (2024-H2–2025-H2). `
  + `It is only roughly calibrated: it covered ${wf.validation.toFixed(1)}% on the frozen Jan–Jun 2026 forecast (one window, judged by a 75–85% target written after the raw 2026 result), but only ${WIDTH_FACTOR_2024H2_COV}% on Jul–Dec 2024.`;
const bandKind = records => {
  const labels = [...new Set((Array.isArray(records) ? records : []).map(r =>
    r && typeof r.interval_method === 'string' && r.interval_method ? r.interval_method : null))];
  const label = labels.length === 1 ? labels[0] : null;
  const raw = label && /^raw: (.+)$/.exec(label);
  return {
    label,
    conformal: !!label && /^split-conformal \S+, fit on validation$/.test(label),
    shifted: !!label && /^bias-shifted rolling-origin conformal \S+, .+, fit on data to val_end$/.test(label),
    // A rolling-origin conformal band (Prophet, seasonal naive): set from the model's own recent errors on data to val_end.
    rolling: !!label && /^rolling-origin conformal \S+, .+, fit on data to val_end$/.test(label),
    widthFactor: parseWidthFactor(label),
    rawReason: raw ? raw[1] : null,
    labelled: labels.some(l => l !== null),
  };
};

/* ── Results ───────────────────────────────────────────────────── */
const Results = () => {
  const [chart, setChart] = useState('roc');
  const [fcModel, setFcModel] = useState('sarima');
  // A model highlighted from any table also selects it in the Intervals chart.
  const [hl] = useModelHighlight();
  useEffect(() => { if (hl && FC_MODELS[hl]) setFcModel(hl); }, [hl]);
  // Best-model tile is derived from the same file the WAPE chart and the
  // Benchmarks table read, so its model name, WAPE and model count cannot drift.
  const cmpRes = useSiteData('model_comparison.json');
  const fcRes = useSiteData('forecasts.json');
  const split = comparisonSplit(fcRes, cmpRes);
  const hs = headlineStats(cmpRes, fcRes);
  const sar = hs && hs.sarima;
  const wfRes = widthFactor(sar);
  const ahead = hs ? [
    hs.prophet && hs.prophet !== hs.best && `Prophet at ${fmtPct(hs.prophet.WAPE_pct)}`,
    hs.naive && hs.naive !== hs.best && `a seasonal-naïve baseline at ${fmtPct(hs.naive.WAPE_pct)}`,
  ].filter(Boolean) : [];
  const cmpRows = siteRows(cmpRes).filter(r => r && r.WAPE_pct != null);
  const bestRow = cmpRows.length ? cmpRows.reduce((a, b) => (b.WAPE_pct < a.WAPE_pct ? b : a)) : null;
  const bestNote = bestRow ? `lowest of ${cmpRows.length} models`
    : !cmpRes ? 'loading…'
    : siteFailed(cmpRes) ? 'model_comparison.json could not be loaded'
    : 'no scored models in model_comparison.json';
  // WAPE chart subtitle: split, window and station-months all come from the data.
  const wapeSub = !split ? 'Loading the model comparison…'
    : siteFailed(cmpRes) ? 'model_comparison.json could not be loaded'
    : `${split.label[0].toUpperCase()}${split.label.slice(1)}${split.n != null ? ` · ${split.n.toLocaleString('en-US')} station-months` : ''} · lower WAPE is better`;
  // The Intervals chart (charts.jsx Calibration) draws forecasts.json's
  // P10/P90; its subtitle names that band. Loading, an unreadable file, an
  // unlabelled (older) export or mixed labels keep the plain subtitle.
  // forecasts.json comes from the shared loader (fcRes above), so the page
  // still makes one request for it.
  const FC = FC_MODELS[fcModel];
  const fcFiles = useFcFiles();
  const fcRecords = siteRows(fcFiles[fcModel]);
  const chartBand = bandKind(fcRecords);
  const chartBandNote = chartBand.conformal
    ? ` · P10–P90 range set from the model's errors on ${BAND_FIT_WINDOW}, not a validated 80% interval`
    : chartBand.shifted
      ? ` · P10–P90 range re-centred on the model's recent errors (forecasts made ${BAND_POOL_WINDOW})`
    : chartBand.rolling
      ? ` · P10–P90 range set from the model's recent errors on data through ${BAND_FIT_END}, not a validated 80% interval`
    : chartBand.widthFactor
      ? ` · P10–P90 is the model's own band narrowed by k = ${chartBand.widthFactor.k.toFixed(2)} (fitted on windows that include this one; ${chartBand.widthFactor.validation.toFixed(1)}% on Jan–Jun 2026)`
    : chartBand.rawReason
      ? " · P10–P90 is the model's own band, not a validated 80% interval"
      : '';
  return (
    <section id="results" style={{ background:'var(--bg-muted)' }}>
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Results</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>Accurate point forecasts across all 50 stations.</h2>
            <p className="lede" style={{ maxWidth:'60ch' }}>{hs ? `${shortModel(hs.best.model)} reaches ${fmtPct(hs.best.WAPE_pct)} WAPE on the ${holdoutLabel(hs)}${ahead.length ? `, ahead of ${ahead.join(' and ')}` : ''}. No point-forecast setting was tuned on that window, but SARIMA was chosen as the deployed model after it was scored.` : 'Loading the model comparison…'} Interval methods were revised after three looks at that window, so its coverage figures are not clean holdout numbers.{wfRes ? ` SARIMA's band was checked once more on the frozen Jan–Jun 2026 forecast: ${wfRes.validation.toFixed(1)}% coverage, one window.` : ''}</p>
          </div></Reveal>
        </div>
        <div className="results-grid">
          <Reveal className="card chart-card">
            <div className="chart-head">
              <div>
                <h3>{chart === 'roc' ? 'WAPE by model — test set' : 'Forecast intervals — Embarcadero'}</h3>
                <p>{chart === 'roc' ? wapeSub : `P10 / P50 / P90 ${FC.label} forecast with actual riders${chartBandNote} · Embarcadero (highest-volume BART station)`}</p>
              </div>
              <div className="chip-grp">
                <button className={chart==='roc'?'on':''} onClick={()=>setChart('roc')}>WAPE</button>
                <button className={chart==='cal'?'on':''} onClick={()=>setChart('cal')}>Intervals</button>
              </div>
            </div>
            {chart === 'cal' && (
              <div className="chip-grp" role="group" aria-label="Forecast model" style={{ marginBottom: 10 }}>
                {FC_ORDER.map(k => (
                  <button key={k} className={fcModel===k?'on':''} onClick={()=>setFcModel(k)}>{FC_MODELS[k].short}</button>
                ))}
              </div>
            )}
            <div>{chart === 'roc' ? <ROCCurve /> : <Calibration model={fcModel} />}</div>
          </Reveal>
          <Reveal delay="1" className="card chart-card">
            <div className="chart-head">
              <div>
                <h3>Test-window accuracy</h3>
                <p>Station-months · test period{hs && hs.window ? ` ${hs.window}` : ''} · 50 BART stations</p>
              </div>
            </div>
            <div className="cm">
              <div className="cm-cell tp"><div className="v">{bestRow ? bestRow.WAPE_pct.toFixed(1) + '%' : '—'}</div><div className="l">WAPE · {bestRow ? bestRow.model : 'lowest model'}</div><div className="text-muted" style={{ fontSize:11 }}>{bestNote}</div></div>
              <div className="cm-cell tn"><div className="v">{hs ? fmtK(hs.best.MAE) : '—'}</div><div className="l">MAE (riders/mo)</div><div className="text-muted" style={{ fontSize:11 }}>{hs && hs.prophet && hs.prophet !== hs.best ? `vs ${fmtK(hs.prophet.MAE)} Prophet` : ''}</div></div>
              <div className="cm-cell fp"><div className="v">P10/P90</div><div className="l">published bands</div><div className="text-muted" style={{ fontSize:11 }}>{hs && hs.covLo != null ? `${Math.round(hs.covLo)}–${Math.round(hs.covHi)}% ` : ''}vs nominal 80%</div></div>
              <div className="cm-cell fn"><div className="v">50 sta.</div><div className="l">all BART stations</div><div className="text-muted" style={{ fontSize:11 }}>no station excluded</div></div>
            </div>
            <div className="text-muted" style={{ fontSize: 13 }}>
              {`SARIMA airline (0,1,1)(0,1,1,12): WAPE ${fmtPct(sar && sar.WAPE_pct)} · MAE ${fmtInt(sar && sar.MAE)} riders/month · ${holdoutLabel(hs)}${hs && hs.n != null ? ` · ${fmtInt(hs.n)} station-months` : ''}`}
            </div>
          </Reveal>
        </div>
      </div>
    </section>
  );
};

/* ── Map demo: teaser card linking to standalone map page ──────── */
const Demo = () => {
  const features = [
    { icon: '🗺', title: 'Interactive map', desc: '50 BART stations at GTFS coordinates on six real routes, plus 39 VTA stops at approximate positions.' },
    { icon: '🌡', title: 'Heat overlay', desc: 'Color-coded relative load index: green → amber → coral as the index rises.' },
    { icon: '⏱', title: 'Hour scrubber', desc: 'Drag the slider or hit Play to step an illustrative hour-of-day curve through a full 24-hour day.' },
    { icon: '🌧', title: 'Weather + events', desc: 'Toggle rain, heat, or a major event to apply an illustrative adjustment. These effects are not modeled.' },
  ];
  return (
    <section id="demo">
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Map demo</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>Explore the network on a map.</h2>
            <p className="lede" style={{ maxWidth:'60ch' }}>
              An interactive Google Maps view of BART and VTA. Each BART station's base level comes from
              its measured average monthly boardings over the latest 12 months (stations_ridership.json,
              BART Total Trips). The hour-of-day, day, weather and event effects and all VTA levels
              are illustrative, not modeled. Scrub through the hour, change the day, add weather or
              a major event, and the heat overlay updates as you change them.
            </p>
          </div></Reveal>
        </div>

        <Reveal className="card" style={{ padding:'32px' }}>
          <div style={{ display:'grid', gridTemplateColumns:'repeat(auto-fit,minmax(200px,1fr))', gap:20, marginBottom:32 }}>
            {features.map(f => (
              <div key={f.title} style={{ display:'flex', gap:14, alignItems:'flex-start' }}>
                <div style={{ fontSize:28, lineHeight:1, flexShrink:0 }}>{f.icon}</div>
                <div>
                  <div style={{ fontWeight:600, fontSize:14, marginBottom:4 }}>{f.title}</div>
                  <div style={{ fontSize:13, color:'var(--ink-muted)', lineHeight:1.5 }}>{f.desc}</div>
                </div>
              </div>
            ))}
          </div>
          <div style={{ display:'flex', gap:12, flexWrap:'wrap', alignItems:'center' }}>
            <a
              href="transit-demo.html?v=28"
              target="_blank"
              rel="noopener noreferrer"
              style={{
                display:'inline-flex', alignItems:'center', gap:8,
                padding:'12px 24px', borderRadius:10, background:'var(--primary)',
                color:'var(--bg)', fontWeight:600, fontSize:15, textDecoration:'none',
                fontFamily:'var(--display)',
              }}>
              Open Interactive Map ↗
            </a>
            <span style={{ fontSize:13, color:'var(--ink-muted)' }}>
              Opens in a new tab · Google Maps, with an OpenStreetMap fallback · no install required
            </span>
          </div>
        </Reveal>
      </div>
    </section>
  );
};

/* SARIMA's WAPE on three half-year holdouts, from the project review of
   2026-10-28 (docs/review-2026-10-28.md). Not in model_comparison.json, which
   scores the latest window only; update here if the review is re-run. */
const REVIEW_HALF_YEARS = [
  { window:'Jul–Dec 2024', wape:'6.36' },
  { window:'Jan–Jun 2025', wape:'4.27' },
  { window:'Jul–Dec 2025', wape:'3.21' },
];

/* The two methods the report adds in December, which this site's exports do
   not carry: a pooled regression (docs/pooled_baseline.json) and ETS
   (docs/ets_baseline.json). WAPE by window from each file's by_origin; the
   test-window station-level tie with SARIMA from docs/significance.json
   (tests_by_window, 2025-H2, SARIMA vs pooled). Strings, so they print as the
   report prints them; update here if those scripts are re-run. */
const REPORT_BASELINES = {
  pooled: { name: 'pooled model', wape: { '2024-H2': 4.81, '2025-H1': 4.59, '2025-H2': 4.00 },
            test: { wape: '4.00%', sarimaBetter: 31, p: '0.08' } },
  ets:    { name: 'ETS', wape: { '2024-H2': 5.03, '2025-H1': 5.48, '2025-H2': 4.06 },
            test: { wape: '4.06%' } },
};

/* Persistence (every month = the origin month's actual), the third method the
   report scores on the test window that this site does not carry:
   docs/significance.json, baselines_by_origin, 2025-H2. The four site models
   plus pooled, ETS and persistence are the report's seven methods. */
const PERSISTENCE_TEST_WAPE = 7.41;

/* True when the site's best model (hs.best, scored on the Jul–Dec 2025 test
   window) also beats the three report-only methods there, so "lowest of seven"
   is what the numbers say. Otherwise the copy falls back to "the four site
   models". */
const lowestOfSeven = hs => !!hs && [REPORT_BASELINES.pooled.wape['2025-H2'], REPORT_BASELINES.ets.wape['2025-H2'], PERSISTENCE_TEST_WAPE]
  .every(w => hs.best.WAPE_pct < w);

/* The clean test on Jan–Jun 2026 (docs/alternatives_2026_score.json): the frozen
   SARIMA forecast against the other single methods run on it (pooled, ETS,
   Prophet, seasonal naive, and persistence in docs/persistence_2026h1.json;
   Chronos-1 was not run on 2026). SARIMA has the lowest WAPE of those six,
   but the pooled regression is a statistical tie (Wilcoxon, 29 of 50
   stations, p = 0.1117). The SARIMA + pooled average (4.10%) is not a single
   method, hence "single method"; and the claim is only made "on Jan–Jun
   2026": pooled was lower on Jul–Nov 2026 (H2_2026 below). */
const CLEAN_2026 = { sarima: '4.21%', pooled: '4.43%', sarimaBetter: 29, p: '0.11' };

/* Jul–Nov 2026 from a June 2026 origin (docs/score_2026_h2.json), scored after
   the data arrived, so not a frozen test. SARIMA and pooled are a tie
   (p = 0.191); the SARIMA + pooled average beats SARIMA (p = 0.0008156), which
   makes it the lead candidate for the next frozen test. SARIMA stays the
   deployed model: it is the only method frozen before 2026 and, unlike the
   pooled model and the average, it has a P10–P90 band. */
const H2_2026 = { sarima: '3.21%', pooled: '2.73%', pooledP: '0.19', average: '2.52%', averageP: '0.0008' };

/* Trip-weighted WAPE gap, SARIMA minus pooled, in points, with its 95% station
   bootstrap interval (docs/wape_difference_ci.json). Negative = SARIMA better.
   The interval excludes zero on the test window only, not on Jan–Jun 2025. */
const POOLED_GAP = {
  test:   { pp: '−0.79', ci: '[−1.34, −0.22]' },   // 2025-H2
  h1_2025: { pp: '−0.32', ci: '[−1.09, +0.58]' },  // 2025-H1
};

/* SARIMA's WAPE on each half-year holdout, oldest first, for the Method and
   Benchmarks copy: from backtest_windows.json when it is usable (bt from
   backtestStats), else the review's three figures (fromReview). `latestBest`
   is whether the latest window's figure is the lowest of them. */
const halfYearFigures = bt => {
  const w = sarimaAcrossWindows(bt);
  const rows = w && w.length > 1 ? w.map(x => ({ window: x.label, wape: x.wape.toFixed(2) })) : REVIEW_HALF_YEARS;
  const v = rows.map(r => +r.wape);
  return { rows, fromReview: !(w && w.length > 1), latestBest: v[v.length - 1] === Math.min(...v) };
};

/* ── Benchmarks + Recommendations ──────────────────────────────── */
const Benchmarks = () => {
  const hy = halfYearFigures(backtestStats(useSiteJson('backtest_windows.json')));
  const hyWord = ['', 'one', 'two', 'three', 'four', 'five'][hy.rows.length] || String(hy.rows.length);
  const cmpRes = useSiteData('model_comparison.json');
  const cmpFailed = siteFailed(cmpRes);
  const cmpData = cmpRes ? siteRows(cmpRes).filter(Boolean) : null;
  const hs = headlineStats(cmpRes, useSiteData('forecasts.json'));
  const benchScope = hs ? [hs.window, hs.n != null && `${fmtInt(hs.n)} station-months`].filter(Boolean).join(', ') : '';
  const benchLede = `All four site models evaluated on the same temporal split${benchScope ? ` (${benchScope})` : ''}. Their point-forecast settings were not tuned on this holdout, but SARIMA was chosen as the deployed model after seeing it, and interval methods were revised after three looks at it. Lower WAPE and MAE is better.`
    + (hs ? ` ${shortModel(hs.best.model)} reaches ${fmtPct(hs.best.WAPE_pct)} WAPE${hs.prophet && hs.prophet !== hs.best ? `, ahead of Prophet at ${fmtPct(hs.prophet.WAPE_pct)}` : ''}.` : '')
    + ` The report also scores a pooled regression (${REPORT_BASELINES.pooled.test.wape} WAPE) and ETS (${REPORT_BASELINES.ets.test.wape}), both added in December; at station level SARIMA and the pooled model are a statistical tie (SARIMA better at ${REPORT_BASELINES.pooled.test.sarimaBetter} of 50 stations, p = ${REPORT_BASELINES.pooled.test.p}).`
    + ` Weighted by trips, the gap favours SARIMA on the test window only: ${POOLED_GAP.test.pp} points (95% CI ${POOLED_GAP.test.ci}), not on Jan–Jun 2025 (${POOLED_GAP.h1_2025.pp}, ${POOLED_GAP.h1_2025.ci}).`
    + ` On the clean test, SARIMA (${CLEAN_2026.sarima} WAPE) is the lowest single method on Jan–Jun 2026, but still tied with the pooled model (${CLEAN_2026.pooled}, SARIMA better at ${CLEAN_2026.sarimaBetter} of 50 stations, p = ${CLEAN_2026.p}).`
    + ` On Jul–Nov 2026, scored after the data arrived, SARIMA had ${H2_2026.sarima} and the pooled model ${H2_2026.pooled} (a tie, p = ${H2_2026.pooledP}); their average had ${H2_2026.average}, better than SARIMA (p = ${H2_2026.averageP}), so the average is the lead candidate for the next frozen test.`;
  // Chronos recommendation: figures from the comparison; the ranking claims are
  // kept only while the numbers still say so.
  const chr = hs && hs.chronos;
  const chrRank = chr ? [
    hs.naive && chr.WAPE_pct < hs.naive.WAPE_pct && `ahead of seasonal-naïve at ${fmtPct(hs.naive.WAPE_pct)}`,
    hs.sarima && hs.prophet && chr.WAPE_pct > hs.sarima.WAPE_pct && chr.WAPE_pct > hs.prophet.WAPE_pct && 'behind both classical baselines',
  ].filter(Boolean) : [];
  const chronosRec = chr
    ? `Zero-shot Chronos-1 (chronos-t5-small) scores ${fmtPct(chr.WAPE_pct)} WAPE here${chrRank.length ? ` — ${chrRank.join(', ')}` : ''}. It also runs univariate, since the pipeline cannot pass covariates to this checkpoint. Fixing that, then fine-tuning per station cluster, is the path worth testing.`
    : 'Zero-shot Chronos-1 (chronos-t5-small) runs univariate, since the pipeline cannot pass covariates to this checkpoint. Fixing that, then fine-tuning per station cluster, is the path worth testing.';

  const MODEL_LABELS = {
    'SARIMA': 'SARIMA airline (0,1,1)(0,1,1,12)',
    'Prophet': 'Prophet (per-station)',
    'SeasonalNaive': 'Seasonal naive',
  };

  const scoredWAPEs = cmpData ? cmpData.map(r => r.WAPE_pct).filter(v => v != null) : [];
  const bestWAPE = scoredWAPEs.length ? Math.min(...scoredWAPEs) : null;

  const dataRows = cmpData ? [
    ...cmpData.map(r => ({
      m: MODEL_LABELS[r.model] || r.model,
      wape: r.WAPE_pct != null ? r.WAPE_pct.toFixed(1)+'%' : '—',
      mape: r.MAPE_pct != null ? r.MAPE_pct.toFixed(1)+'%' : '—',
      // fmtK (one decimal, '5.5k'), as in every other MAE on the page.
      mae:  r.MAE  != null ? fmtK(r.MAE) : '—',
      relW: r.WAPE_pct,
      best: r.WAPE_pct != null && r.WAPE_pct === bestWAPE,
      k: modelKey(r.model), raw: r,
    })),
  ] : [];
  const [hl] = useModelHighlight();
  const bs = useSort();
  const benchRows = bs.apply(dataRows, {
    model: r => r.m, wape: r => r.raw.WAPE_pct, mape: r => r.raw.MAPE_pct, mae: r => r.raw.MAE,
  });

  // Evidence behind each recommendation, from the copy and the exports.
  const btE = backtestStats(useSiteJson('backtest_windows.json'));
  const btOk = btE && !btE.failed;
  const chrWins = btOk ? btE.windows.filter(w => btE.byWin[w.id].chronos) : [];
  const chrLast = chrWins.length ? btE.byWin[chrWins[chrWins.length - 1].id].chronos : null;
  const nStations = new Set(siteRows(useSiteData(FC_MODELS.sarima.file)).map(r => r && r.station_id).filter(Boolean)).size;
  const recEvidence = [
    // 3.79 / 3.21 are REC 01's own figures (docs/covariate-experiment.md).
    { body: <>The pre-registered covariate experiment (docs/covariate-experiment.md) ran the leaderboard SARIMA on the test window with and without the covariates: <b>3.79%</b> WAPE with observed weather against <b>3.21%</b> without. No ranked model reads the weather or game columns.</>,
      href:'#data', label:'See the feature catalog' },
    { body: chrWins.length
        ? <>Chronos-1 zero-shot WAPE by half-year window: {chrWins.map((w, j) => <React.Fragment key={w.id}>{j ? ', ' : ''}<b>{btE.byWin[w.id].chronos.wape.toFixed(2)}%</b> ({w.label})</React.Fragment>)}.{chrLast && chrLast.beats != null ? <> In the latest window SARIMA beats it at {chrLast.beats}{nStations ? ` of ${nStations}` : ''} stations.</> : null}</>
        : <>{chronosRec}</>,
      href: btOk ? '#why-windows' : '#why-sarima', label: btOk ? 'See every model across the windows' : 'See why SARIMA' },
    { body: <>Not measured. Ridership comes from BART's monthly reports, downloaded by hand because bart.gov blocks automated downloads; no 511 data is in the feature store, so no figure on this page uses it.</>,
      href:'#mth-01', label:'See Method step 01: data ingestion' },
  ];

  const recs = [
    { n:'01', t:'Keep weather and Sharks games out of the monthly forecast.', d:"The only event data ingested is a Sharks home-game schedule (the pipeline has no Ticketmaster key). It and the weather now run through December 2025, the end of the test window. A pre-registered experiment added them to the leaderboard SARIMA: observed weather made the test forecast worse (3.79% against 3.21% WAPE) and Sharks games made no measurable difference, so at monthly station totals they do not help. Not tested: a daily or hourly grain, a model that pools one effect across stations, and events other than Sharks games.", who:'Operations Control' },
    { n:'02', t:'Fine-tune Chronos per station cluster.', d:chronosRec, who:'Data / ML' },
    { n:'03', t:'Test fresher data sources.', d:"The model trains on BART's monthly ridership reports. The 511 SF Bay API offers real-time stop monitoring and historical stop observations (arrival times, not ridership counts); an earlier fetcher for them is archived in the repo's legacy/ folder, and no 511 data is joined into the feature store. Whether they would cut data staleness, and how much of the residual error staleness accounts for, has not been measured.", who:'Data / IT' },
  ];
  return (
    <>
      <section id="bench">
        <div className="wrap">
          <div className="section-h">
            <Reveal><div className="eyebrow"><span className="pip" /> Benchmarks</div></Reveal>
            <Reveal delay="1"><div className="row">
              <h2>How we stack up.</h2>
              <p className="lede" style={{ maxWidth:'60ch' }}>{benchLede}</p>
            </div></Reveal>
          </div>
          <Reveal className="card bench">
            <div style={{ overflowX:'auto' }}>
            <table>
              <thead>
                <tr>
                  <SortTh k="model" s={bs}>Model</SortTh>
                  <SortTh k="wape" s={bs} style={{ textAlign:'right' }}>WAPE %</SortTh>
                  <SortTh k="mape" s={bs} style={{ textAlign:'right' }}>MAPE %</SortTh>
                  <SortTh k="mae" s={bs} style={{ textAlign:'right' }}>MAE (riders/mo)</SortTh>
                  <th>Relative</th>
                </tr>
              </thead>
              <tbody>
                {cmpData === null ? (
                  <tr><td colSpan={5} style={{ textAlign:'center', color:'var(--ink-muted)', padding:'20px 10px' }}>Loading…</td></tr>
                ) : cmpFailed ? (
                  <tr><td colSpan={5} style={{ textAlign:'center', color:'var(--ink-muted)', padding:'20px 10px' }}>The model comparison (model_comparison.json) could not be loaded. Reload the page to try again.</td></tr>
                ) : benchRows.map((r,i) => (
                  <tr key={r.m} className={`${r.best?'best':''}${hl && r.k === hl ? ' hl' : ''}`}>
                    <td className="model">
                      <ModelBtn k={r.k}>{r.m}</ModelBtn>
                      {r.note && <span style={{ display:'block', fontSize:11, color:'var(--ink-muted)', fontWeight:400, marginTop:2 }}>{r.note}</span>}
                    </td>
                    <td className="num">{r.wape}</td>
                    <td className="num">{r.mape}</td>
                    <td className="num">{r.mae}</td>
                    <td className="barcell"><span className="b"><i style={{ '--w': r.relW != null ? Math.min(1, bestWAPE / r.relW) : 0 }} /></span></td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
            <p className="text-muted" style={{ fontSize: 13, margin:0, padding:'14px 18px 16px', borderTop:'1px solid var(--line)' }}>
              The same SARIMA, refit for each half-year holdout, scored {hy.rows.map(h => `${h.wape}% WAPE (${h.window})`).join(', ')}.
              {` The headline figure is ${hy.latestBest ? 'the best' : 'not the best'} of the ${hyWord}. `}
              {hy.fromReview ? 'The earlier figures come from the project review of 2026-10-28 (docs/review-2026-10-28.md), not from the exported data above.' : 'All of them come from backtest_windows.json, which runs every model on each window.'}
              {' '}Click a column heading to sort; click a model name to highlight it in every table and chart on the page, and again to clear it.
            </p>
          </Reveal>
        </div>
      </section>
      <section id="recs">
        <div className="wrap">
          <div className="section-h">
            <Reveal><div className="eyebrow"><span className="pip" /> Recommendations</div></Reveal>
            <Reveal delay="1"><div className="row">
              <h2>What BART planners should do next.</h2>
              <p className="lede" style={{ maxWidth:'46ch' }}>Three next steps, drawn from what the benchmark and its audit show.</p>
            </div></Reveal>
          </div>
          <div className="recs">
            {recs.map((r,i) => (
              <Reveal key={i} delay={i+1} className="card rec">
                <div className="num">REC {r.n}</div>
                <h3>{r.t}</h3>
                <p>{r.d}</p>
                <Disclosure label="Evidence" openLabel="Hide evidence">
                  <div className="ev">
                    <p>{recEvidence[i].body}</p>
                    <a className="ev-link" href={recEvidence[i].href}>{recEvidence[i].label} <I.arrowR /></a>
                  </div>
                </Disclosure>
                <span className="who">For: {r.who}</span>
              </Reveal>
            ))}
          </div>
          <div style={{ height: 36 }} />
          <Reveal>
            <div className="pull">
              "Forecasts on dashboards don't change service. A forecast with three reasons next to it does."
              <cite>— project takeaway</cite>
            </div>
          </Reveal>
        </div>
      </section>
    </>
  );
};

/* ── Why SARIMA: every model, three windows ────────────────────────
   Everything on this panel is read from the data: the per-model figures from
   model_comparison.json (the latest window), "stations SARIMA beats" and the
   three-window table from backtest_windows.json, the chart from the four
   forecast exports. The lede says which windows SARIMA won and names any it
   lost; nothing here assumes SARIMA is first. */
const WhySarima = () => {
  const cmpRes = useSiteData('model_comparison.json');
  const btRes = useSiteJson('backtest_windows.json');
  const files = useFcFiles();
  const bt = backtestStats(btRes);
  const cmp = siteRows(cmpRes).filter(r => r && modelKey(r.model) && typeof r.WAPE_pct === 'number');
  const cmpBy = {}; cmp.forEach(r => { cmpBy[modelKey(r.model)] = r; });
  const wfTab = widthFactor(cmpBy.sarima);
  const stationCount = new Set(siteRows(files.sarima).map(r => r && r.station_id).filter(Boolean)).size;
  const fcSpan = monthSpan(siteRows(files.sarima));
  const name = k => FC_MODELS[k].short;
  const f2 = v => (typeof v === 'number' && isFinite(v) ? v.toFixed(2) + '%' : '—');

  const ok = bt && !bt.failed;
  const last = ok ? bt.windows[bt.windows.length - 1] : null;
  const lastRows = ok ? bt.byWin[last.id] : {};

  // Lede: which windows SARIMA won, and which it lost.
  let lede;
  if (!btRes) lede = 'Loading the backtest…';
  else if (!ok) lede = `The backtest (backtest_windows.json) could not be used${bt.reason ? ` (${bt.reason})` : ''}, so only the latest window is compared here. Reload the page to try again.`;
  else {
    const N = bt.windows.length;
    const lost = bt.windows.filter(w => bt.bestByWindow[w.id] !== 'sarima');
    const word = ['zero', 'one', 'two', 'three', 'four', 'five'][N] || String(N);
    const gaps = bt.windows.filter(w => bt.bestByWindow[w.id] === 'sarima').map(w => {
      const others = Object.entries(bt.byWin[w.id]).filter(([k]) => k !== 'sarima').map(([, v]) => v.wape);
      return others.length ? Math.min(...others) - bt.byWin[w.id].sarima.wape : null;
    }).filter(v => v != null);
    if (!lost.length) {
      lede = `Among the four models on this site, SARIMA has the lowest WAPE in all ${word} half-year windows (${bt.windows.map(w => `${w.label}: ${f2(bt.byWin[w.id].sarima.wape)}`).join('; ')}).`
        + (gaps.length ? ` Its lead over the next-best model is ${Math.min(...gaps).toFixed(2)}–${Math.max(...gaps).toFixed(2)} percentage points.` : '');
    } else {
      lede = `Among the four models on this site, SARIMA has the lowest WAPE in ${N - lost.length} of ${N} half-year windows. `
        + lost.map(w => { const bk = bt.bestByWindow[w.id]; return `In ${w.label}, ${name(bk)} was lower (${f2(bt.byWin[w.id][bk].wape)} against SARIMA's ${f2(bt.byWin[w.id].sarima.wape)}).`; }).join(' ');
    }
    // The report's pooled model and ETS (REPORT_BASELINES) beat SARIMA only
    // on 2024-H2, the window their settings were chosen on. The literal is
    // used because TUNED_WINDOW is declared further down this component.
    const t = bt.byWin['2024-H2'];
    const below = t && t.sarima ? Object.values(REPORT_BASELINES).filter(r => r.wape['2024-H2'] < t.sarima.wape) : [];
    if (below.length) {
      lede += ` The report's ${below.map(r => `${r.name} (${f2(r.wape['2024-H2'])})`).join(' and ')} ${below.length > 1 ? 'were' : 'was'} also lower than SARIMA in Jul–Dec 2024, the window ${below.length > 1 ? 'their' : 'its'} settings were chosen on.`;
    }
  }

  // Consistency: the backtest's latest window must agree with the leaderboard.
  const mismatches = ok ? Object.keys(lastRows).filter(k => cmpBy[k] && Math.abs(lastRows[k].wape - cmpBy[k].WAPE_pct) > 0.06) : [];

  const models = ok ? bt.models : FC_ORDER.filter(k => cmpBy[k]);
  const beatsCell = k => {
    if (k === 'sarima') return '—';
    const b = ok && lastRows[k] ? lastRows[k].beats : null;
    return b != null ? `${b}${stationCount ? ` of ${stationCount}` : ''} stations` : '—';
  };
  const bestLatest = cmp.length ? cmp.reduce((a, b) => (b.WAPE_pct < a.WAPE_pct ? b : a)) : null;

  const [hl] = useModelHighlight();
  const hlCls = k => (hl && k === hl ? ' hl' : '');
  const ws = useSort();   // latest-window table
  const wws = useSort();  // three-window table
  const latestKeys = ws.apply(cmp.length ? FC_ORDER.filter(k => cmpBy[k]) : [], {
    model: k => name(k), wape: k => cmpBy[k].WAPE_pct, mae: k => cmpBy[k].MAE,
    cov: k => cmpBy[k].Coverage_pct, beats: k => (ok && lastRows[k] ? lastRows[k].beats : null),
  });
  const winGetters = { model: k => name(k) };
  if (ok) bt.windows.forEach(w => { winGetters[w.id] = k => (bt.byWin[w.id][k] ? bt.byWin[w.id][k].wape : null); });
  const winKeys = ok ? wws.apply(bt.models, winGetters) : [];

  // The model configs were tuned on the 2024-H2 window (board row S11-02:
  // "Prophet wins 2024-H2, the window both configs were tuned on"), so it is
  // not a clean holdout. The note names that window's winner and the winner
  // of each other window from the data.
  const TUNED_WINDOW = '2024-H2';
  const tuned = ok ? bt.windows.find(w => w.id === TUNED_WINDOW) : null;
  const clean = ok ? bt.windows.filter(w => w.id !== TUNED_WINDOW) : [];
  const cleanWinners = [...new Set(clean.map(w => bt.bestByWindow[w.id]))];
  const tunedNote = tuned ? (() => {
    const tw = bt.bestByWindow[tuned.id];
    const cleanTxt = !clean.length ? ''
      : cleanWinners.length === 1
        ? ` On the ${clean.length === 2 ? 'two' : clean.length} windows the configs were not tuned on (${clean.map(w => `${w.id}, ${w.label}`).join('; ')}), ${name(cleanWinners[0])} has the lowest WAPE${clean.length > 1 ? ' in both' : ''}.`
        : ` On the windows the configs were not tuned on: ${clean.map(w => `${w.id}, ${name(bt.bestByWindow[w.id])}`).join('; ')} has the lowest WAPE.`;
    return <><b>† {tuned.id} ({tuned.label}) is not a clean holdout:</b> Prophet's Fourier order and SARIMA's airline order were chosen by inspecting it (configs/model.yaml), so read {name(tw)}'s lowest WAPE of these four there with that in mind.{cleanTxt}</>;
  })() : null;

  return (
    <section id="why-sarima">
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Why SARIMA</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>{`Four models${ok ? `, ${['', 'one', 'two', 'three', 'four', 'five'][bt.windows.length] || bt.windows.length} half-year windows` : ''}: how they compare.`}</h2>
            <p className="lede" style={{ maxWidth:'60ch' }}>{lede}</p>
          </div></Reveal>
        </div>

        <div className="results-grid">
          <Reveal className="card chart-card">
            <div className="chart-head">
              <div>
                <h3>Each model, latest window</h3>
                <p>{ok ? `${last.label} · ` : ''}{cmp.length && cmp[0].n_predictions ? `${fmtInt(cmp[0].n_predictions)} station-months · ` : ''}scored by model_comparison.json</p>
              </div>
            </div>
            <div style={{ overflowX:'auto' }}>
              <table className="why-table">
                <thead><tr>
                  <SortTh k="model" s={ws}>Model</SortTh>
                  <SortTh k="wape" s={ws}>WAPE</SortTh>
                  <SortTh k="mae" s={ws}>MAE</SortTh>
                  <SortTh k="cov" s={ws} title="Share of station-months inside the model's published P10–P90 band; the nominal level is 80%">Coverage</SortTh>
                  <SortTh k="beats" s={ws}>SARIMA beats it at</SortTh>
                </tr></thead>
                <tbody>
                  {latestKeys.map(k => {
                    const r = cmpBy[k];
                    return (
                      <tr key={k} className={`${bestLatest && r === bestLatest ? 'best' : ''}${hlCls(k)}`}>
                        <td className="model"><ModelBtn k={k}>{name(k)}</ModelBtn></td>
                        <td className="num">{fmtPct(r.WAPE_pct)}</td>
                        <td className="num">{fmtK(r.MAE)}</td>
                        <td className="num">{typeof r.Coverage_pct === 'number' ? `${Math.round(r.Coverage_pct)}%` : '—'}</td>
                        <td className="num">{beatsCell(k)}</td>
                      </tr>
                    );
                  })}
                  {!cmpRes && <tr><td colSpan={5} style={{ textAlign:'center', color:'var(--ink-muted)' }}>Loading…</td></tr>}
                  {siteFailed(cmpRes) && <tr><td colSpan={5} style={{ textAlign:'center', color:'var(--ink-muted)' }}>model_comparison.json could not be loaded.</td></tr>}
                </tbody>
              </table>
            </div>
            <p className="text-muted" style={{ fontSize:12 }}>
              Coverage is the share of station-months inside each model's published P10–P90 band (nominal level 80%): conformal-calibrated for Prophet, Chronos-1 and seasonal naive{wfTab ? `, and for SARIMA its own band narrowed by k = ${wfTab.k.toFixed(2)}, which was fitted on windows that include this one (in-sample; ${wfTab.validation.toFixed(1)}% on Jan–Jun 2026)` : ''}.
              {ok ? '' : ' “SARIMA beats it at” needs the backtest, which is not loaded.'}
              {mismatches.length ? ` Check: backtest_windows.json's ${last.label} figure differs from the leaderboard for ${mismatches.map(name).join(', ')}.` : ''}
            </p>
          </Reveal>
          <Reveal delay="1" className="card chart-card">
            <div className="chart-head">
              <div>
                <h3>Embarcadero — all four forecasts</h3>
                <p>P50 of each model against actual riders{fcSpan ? ` · ${fcSpan.range}` : ''} · the highest-volume BART station</p>
              </div>
            </div>
            <div><ModelCompare width={460} height={300} /></div>
          </Reveal>
        </div>

        {ok && (
          <Reveal id="why-windows" className="card bench" style={{ marginTop:24, scrollMarginTop:96 }}>
            <div style={{ overflowX:'auto' }}>
              <table className="why-windows">
                <thead>
                  <tr>
                    <SortTh k="model" s={wws}>Model · WAPE</SortTh>
                    {bt.windows.map(w => (
                      <SortTh key={w.id} k={w.id} s={wws} className="r" sub={<>
                        <span className="wid">{w.id}{typeof bt.byWin[w.id].sarima.n === 'number' ? ` · n = ${fmtInt(bt.byWin[w.id].sarima.n)}` : ''}</span>
                        {w.id === TUNED_WINDOW && <span className="tuned">† configs tuned here</span>}
                      </>}>
                        {w.label}
                      </SortTh>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {winKeys.map(k => (
                    <tr key={k} className={hlCls(k).trim()}>
                      <td className="model"><ModelBtn k={k}>{name(k)}</ModelBtn></td>
                      {bt.windows.map(w => {
                        const v = bt.byWin[w.id][k];
                        const win = bt.bestByWindow[w.id] === k;
                        return (
                          <td key={w.id} className={`num${win ? ' win' : ''}`}>
                            {v ? <>
                              <b>{f2(v.wape)}</b>
                              <span className="sub">{[v.mae != null && `MAE ${fmtK(v.mae)}`, v.cov != null && `cov ${Math.round(v.cov)}%`].filter(Boolean).join(' · ') || ' '}</span>
                            </> : '—'}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {tunedNote && <p className="tuned-note">{tunedNote}</p>}
            <p className="text-muted" style={{ fontSize:13, margin:0, padding:'14px 18px 16px', borderTop:'1px solid var(--line)' }}>
              Lowest WAPE in each window is shaded. Each model was run on the same three half-year holdouts; coverage (“cov”) is each model's own P10–P90 band in that window (nominal 80%), and calibrators fit on data through {BAND_FIT_END} are not applied to earlier windows, which would leak.
              {typeof bt.source === 'string' && bt.source ? ` Source: ${bt.source}` : ''}{typeof bt.generatedBy === 'string' && bt.generatedBy ? ` (${bt.generatedBy})` : ''}.
            </p>
          </Reveal>
        )}
      </div>
    </section>
  );
};

/* ── Caltrain ─────────────────────────────────────────────────────
   One systemwide monthly series, the same four models, half-year holdouts.
   Every number here is read from the four exports (scripts/export_website_data.py
   --caltrain): caltrain_series.json, caltrain_forecast.json,
   caltrain_leaderboard.json, caltrain_station_annual.json. The only fixed text
   is CT_METHOD_NOTES, which says in words what each documented method change
   was (data/caltrain/MANIFEST.md, "Method changes documented by Caltrain"); it
   is keyed by the method_period values in the series and holds no figures. */
const CT_METHOD_NOTES = {
  '2019-02': 'a weekday-weighted ticket-sales model replaced the original estimate',
  '2020-04': 'conductor counts plus Clipper tag-ons replaced the sales model',
  '2023-11': 'an estimate from fare-media sales alone replaced the counts',
  '2025-01': 'each monthly pass began to count as more rides',
};
// Station-year notes from data/caltrain/MANIFEST.md ("Basis of each year", FY2026
// row: FY2026 annual report, section 4.1, quoted on PDF page 14). The change
// against the previous year shown beside it is computed from the data.
const CT_STATION_NOTES = [
  { station: 'Tamien', fy: 2026, from: '2025-06', to: '2026-01',
    text: 'electrified service was suspended there' },
];
// What the estimate rests on from each change on (same source, no figures).
const CT_METHOD_BASIS = {
  '2019-02': 'a weekday-weighted ticket-sales model',
  '2020-04': 'conductor counts plus Clipper tag-ons',
  '2023-11': 'fare-media sales alone',
  '2025-01': 'fare-media sales with more rides counted per monthly pass',
};
const ctWord = n => ['zero', 'one', 'two', 'three', 'four', 'five', 'six', 'seven', 'eight', 'nine', 'ten'][n] || String(n);
const ctSpan = (a, b) => monthSpan([{ month: a }, { month: b }]);
const ctMonths = (a, b) => ctMonthIdx(b) - ctMonthIdx(a) + 1;
const ctPct = v => `${v >= 0 ? '+' : '−'}${Math.abs(v * 100).toFixed(0)}%`;
// windows.csv reasons in words; every figure is the one in the reason.
const ctReason = s => String(s || '')
  .replace(/method_(\d{4})_(\d{2})/g, (_, y, m) => `the ${ctYM(`${y}-${m}`)} method step`)
  .replace(/\belectrified\b/g, 'the electrification step')
  .replace(/insufficient history \((\d+) < (\d+) usable months before the cutoff\)/g,
    (_, a, b) => `insufficient history: ${a} usable months before the cutoff, the rule needs ${b}`)
  .replace(/ is 1 in (\d+) window month\(s\) but has (\d+) < (\d+) months at 1 before the cutoff/g,
    (_, w, p, need) => ` applies to ${w} of the window's months but to ${p} months before the cutoff (the rule needs ${need})`)
  .replace(/; /g, '. ')
  .replace(/(^|\. )([a-z])/g, (_, a, c) => a + c.toUpperCase());

/* Route assistant: the chat panel itself is plain JS (assistant.js), mounted once. */
const RouteAssistant = () => {
  const ref = React.useRef(null);
  /* No service URL yet (assistant.js ASSISTANT_URL is empty): render no section at all. */
  const on = !!(window.TransitAssistant && window.TransitAssistant.configured());
  React.useEffect(() => {
    if (ref.current && window.TransitAssistant && !ref.current.dataset.mounted) {
      ref.current.dataset.mounted = '1';
      window.TransitAssistant.mount(ref.current, {});
    }
  }, []);
  if (!on) return null;
  return (
    <section id="assistant">
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Route assistant</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>Ask how to get there by transit.</h2>
            <p className="lede" style={{ maxWidth:'60ch' }}>
              Type a Bay Area trip and get ranked BART, VTA and Caltrain options. Every time and
              duration comes from Google Routes; Gemini only explains them, and any sentence that
              states a time Google did not give is replaced. The map demo draws the route on the map.
            </p>
          </div></Reveal>
        </div>
        <div className="ta-section-card" ref={ref} />
      </div>
    </section>
  );
};

const Caltrain = () => {
  const serRes = useSiteData('caltrain_series.json');
  const stRes = useSiteData('caltrain_station_annual.json');
  const fcRes = useSiteJson('caltrain_forecast.json');
  const lbRes = useSiteJson('caltrain_leaderboard.json');
  const [hl] = useModelHighlight();
  const ws = useSort();
  const ss = useSort();
  const [hoverMark, setHoverMark] = useState(null);
  const [pinMark, setPinMark] = useState(null);
  const activeMark = pinMark || hoverMark;

  /* Series: span, the excluded gap, method changes, electrification. */
  const series = siteRows(serRes).filter(r => r && ctMonthIdx(r.month) != null && typeof r.awr === 'number')
    .sort((a, b) => a.month.localeCompare(b.month));
  const byMonth = {}; series.forEach(r => { byMonth[r.month] = r; });
  const first = series[0], last = series[series.length - 1];
  const gaps = [];
  series.forEach((r, j) => {
    if (!j) return;
    const a = ctMonthIdx(series[j - 1].month), b = ctMonthIdx(r.month);
    if (b - a > 1) gaps.push({ from: ctIdxYM(a + 1), to: ctIdxYM(b - 1), n: b - a - 1 });
  });
  const methods = [...new Set(series.map(r => r.method_period).filter(Boolean))].sort();
  const elec = series.find(r => r.electrified === 1);
  const markers = [...methods.map(m => ({ id: `m-${m}`, month: m, kind: 'method' })),
    ...(elec ? [{ id: 'elec', month: elec.month, kind: 'elec' }] : [])]
    .sort((a, b) => a.month.localeCompare(b.month)).map((m, j) => ({ ...m, n: j + 1 }));
  // The latest method change with the month before it in the series: its step.
  const stepAt = [...methods].reverse().find(m => byMonth[m] && byMonth[ctIdxYM(ctMonthIdx(m) - 1)]);
  const step = stepAt ? (() => {
    const before = ctIdxYM(ctMonthIdx(stepAt) - 1);
    const yA = ctIdxYM(ctMonthIdx(stepAt) - 12), yB = ctIdxYM(ctMonthIdx(stepAt) - 13);
    return {
      month: stepAt, before, a: byMonth[before].awr, b: byMonth[stepAt].awr,
      ch: byMonth[stepAt].awr / byMonth[before].awr - 1,
      prior: byMonth[yA] && byMonth[yB] ? { month: yA, before: yB, ch: byMonth[yA].awr / byMonth[yB].awr - 1 } : null,
    };
  })() : null;

  /* Leaderboard: windows, verdicts, cells. */
  const lb = lbRes && lbRes.status === 'ok' ? lbRes.body : null;
  const lbOk = !!(lb && Array.isArray(lb.windows) && Array.isArray(lb.rows));
  const windows = lbOk ? lb.windows.filter(w => w && typeof w.window === 'string') : [];
  const admitted = windows.filter(w => w.admitted);
  const testW = windows.find(w => w.role === 'test');
  const cell = {};
  (lbOk ? lb.rows : []).forEach(r => {
    const k = r && modelKey(r.model);
    if (k) (cell[r.window] = cell[r.window] || {})[k] = r;
  });
  // Newest first, so the test and development windows lead (and stay in view at 375 px).
  const tableWins = windows.filter(w => cell[w.window]).slice().reverse();
  const models = FC_ORDER.filter(k => tableWins.some(w => cell[w.window][k]));
  const scored = r => r && r.status === 'ok' && typeof r.wape === 'number';
  const bestIn = {};
  tableWins.forEach(w => {
    const ok = Object.entries(cell[w.window]).filter(([, r]) => scored(r));
    if (ok.length) bestIn[w.window] = ok.reduce((a, c) => (c[1].wape < a[1].wape ? c : a))[0];
  });
  const rejected = windows.filter(w => !w.admitted);
  const scoredMonths = admitted.reduce((s, w) => s + ctMonths(w.start, w.end), 0);
  const winLens = [...new Set(admitted.map(w => ctMonths(w.start, w.end)))];
  const thinNote = admitted.length
    ? `${ctWord(admitted.length).replace(/^./, c => c.toUpperCase())} admitted window${admitted.length > 1 ? 's' : ''}`
      + (winLens.length === 1 ? ` of ${ctWord(winLens[0])} months${admitted.length > 1 ? ' each' : ''}` : '')
      + ` (${scoredMonths} months in all) ${admitted.length > 1 ? 'are' : 'is'} thin evidence, so read this as indicative, not as a measured error rate.`
    : null;
  const winners = [...new Set(admitted.map(w => bestIn[w.window]).filter(Boolean))];
  const name = k => (FC_MODELS[k] ? FC_MODELS[k].short : k);
  const f2 = v => (typeof v === 'number' && isFinite(v) ? `${v.toFixed(2)}%` : '—');
  const winLabel = w => { const s = ctSpan(w.start, w.end); return s ? s.range : w.window; };
  const roleLabel = w => (w.role === 'test' ? 'test' : w.role === 'development' ? 'development' : 'not admitted');

  /* Forecast: the test window's best model. */
  const fc = fcRes && fcRes.status === 'ok' ? fcRes.body : null;
  const fcKey = fc ? modelKey(fc.model) : null;
  const fcRows = fc && Array.isArray(fc.rows) ? fc.rows : [];
  const fcSpan = fcRows.length ? ctSpan(fcRows[0].month, fcRows[fcRows.length - 1].month) : null;
  const fcCell = fc && cell[fc.window] && fcKey ? cell[fc.window][fcKey] : null;
  const fcHits = fcCell && typeof fcCell.coverage_own_band === 'number' && fcCell.n
    ? Math.round(fcCell.coverage_own_band * fcCell.n / 100) : null;

  /* Station table. */
  const stRows = siteRows(stRes).filter(r => r && typeof r.station === 'string' && Number.isFinite(r.fiscal_year));
  const years = [...new Set(stRows.map(r => r.fiscal_year))].sort((a, b) => a - b);
  const yInfo = {}; stRows.forEach(r => { if (!yInfo[r.fiscal_year]) yInfo[r.fiscal_year] = r; });
  const val = {}; stRows.forEach(r => { (val[r.station] = val[r.station] || {})[r.fiscal_year] = r.avg_midweek_boardings; });
  const latestFy = years[years.length - 1];
  // Notes for station-years present in the data, with the change on the previous published year.
  const stNotes = CT_STATION_NOTES.filter(n => val[n.station] && val[n.station][n.fy] != null).map(n => {
    const prevFy = [...years].reverse().find(y => y < n.fy && val[n.station][y] != null);
    return { ...n, prevFy, ch: prevFy != null ? val[n.station][n.fy] / val[n.station][prevFy] - 1 : null };
  });
  const stations = Object.keys(val).sort((a, b) => (val[b][latestFy] || 0) - (val[a][latestFy] || 0));
  const missingFy = years.length ? Array.from({ length: years[years.length - 1] - years[0] + 1 }, (_, j) => years[0] + j).filter(y => !years.includes(y)) : [];
  const fyRange = ys => (ys.length === 1 ? `FY${ys[0]}` : `FY${ys[0]}–FY${ys[ys.length - 1]}`);
  const yHead = fy => (yInfo[fy] && yInfo[fy].basis === 'count' ? String(fy) : `FY${fy}`);
  const yPeriod = fy => {
    const r = yInfo[fy]; if (!r) return '';
    if (r.first_month === r.last_month) return `${ctYM(r.first_month)}${r.basis === 'count' ? ' count' : ''}`;
    const n = ctMonths(r.first_month, r.last_month);
    const s = ctSpan(r.first_month, r.last_month);
    return `${s ? s.range : ''}${n < 12 ? ' only' : ''}`;
  };
  const partial = years.filter(fy => yInfo[fy].basis !== 'count' && ctMonths(yInfo[fy].first_month, yInfo[fy].last_month) < 12);
  const counts = years.filter(fy => yInfo[fy].basis === 'count');
  const estimates = years.filter(fy => yInfo[fy].basis !== 'count');
  const stSorted = ss.apply(stations, Object.assign({ station: s => s }, ...years.map(fy => ({ [fy]: s => val[s][fy] }))));
  const winSorted = ws.apply(models, Object.assign({ model: k => name(k) },
    ...tableWins.map(w => ({ [w.window]: k => (scored(cell[w.window][k]) ? cell[w.window][k].wape : null) }))));

  const loading = !serRes || !stRes || !fcRes || !lbRes;
  const failed = [[serRes, 'caltrain_series.json'], [stRes, 'caltrain_station_annual.json'],
    [fcRes, 'caltrain_forecast.json'], [lbRes, 'caltrain_leaderboard.json']].filter(([r]) => siteFailed(r)).map(([, f]) => f);

  const lede = !first ? (loading ? 'Loading the Caltrain data…' : 'The Caltrain series could not be loaded.')
    : `Caltrain's systemwide average weekday ridership, ${ctYM(first.month)} to ${ctYM(last.month)}: ${series.length} months from its monthly board reports, in a separate store, benchmark and leaderboard so no BART figure above moves. `
      + (lbOk ? `The same four models are scored on half-year holdouts, but only ${ctWord(admitted.length)} of the ${ctWord(windows.length)} candidate half-years pass the admission rule, ${scoredMonths} months of scored forecasts per model in all. That is thin evidence, so read the ranking as provisional.` : '');

  const markNote = m => (m.kind === 'elec' ? 'fully electrified service begins'
    : `method change: ${CT_METHOD_NOTES[m.month] || 'Caltrain changed how it estimates ridership'}`);
  const markBind = m => ({
    'aria-pressed': pinMark === m.id,
    onClick: () => setPinMark(p => (p === m.id ? null : m.id)),
    onPointerEnter: e => { if (e.pointerType === 'mouse') setHoverMark(m.id); },
    onPointerLeave: e => { if (e.pointerType === 'mouse') setHoverMark(null); },
    onFocus: () => setHoverMark(m.id), onBlur: () => setHoverMark(null),
  });

  return (
    <section id="caltrain">
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Caltrain</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>Caltrain: the same four models on a second railway.</h2>
            <p className="lede" style={{ maxWidth:'62ch' }}>{lede}</p>
          </div></Reveal>
        </div>
        {failed.length > 0 && <p className="ct-note" role="status">Could not load {failed.join(', ')}. Reload the page to try again.</p>}

        <Reveal className="card chart-card">
          <div className="chart-head">
            <div>
              <h3>Average weekday ridership by month</h3>
              <p>{first ? `${ctYM(first.month)}–${ctYM(last.month)} · Caltrain's estimate, systemwide · numbered lines mark the changes below` : 'Loading…'}</p>
            </div>
          </div>
          <CaltrainSeriesChart series={series} markers={markers} active={activeMark} />
          {markers.length > 0 && (
            <ol className="ct-marks" aria-label="Changes marked on the chart">
              {markers.map(m => (
                <li key={m.id}>
                  <button type="button" className={`ct-mark${m.kind === 'elec' ? ' elec' : ''}`} {...markBind(m)}>
                    <span className="n" aria-hidden="true">{m.n}</span>
                    <span><b>{ctYM(m.month)}</b> · {markNote(m)}</span>
                  </button>
                </li>
              ))}
            </ol>
          )}
          {gaps.map(g => (
            <p key={g.from} className="ct-gap"><b>{ctYM(g.from)}–{ctYM(g.to)} is a gap, not a dip:</b> these {g.n} months (COVID-19, when service and the counting method both changed) are left out of the store, so they are neither fitted nor scored. The line breaks there rather than joining across it.</p>
          ))}
          {first && (
            <div className="ct-note">
              <b>These are estimates, not counts.</b> Caltrain has no turnstiles or fare gates, so its average weekday ridership is estimated, not counted at the platform: {methods.map((m, j) => `${j ? (j === methods.length - 1 ? ' and from ' : ', from ') : 'from '}${ctYM(m)} on ${CT_METHOD_BASIS[m] || 'a changed method'}`).join('')}.
              {step && <> The step from {ctYM(step.before)} to {ctYM(step.month)} ({fmtInt(step.a)} → {fmtInt(step.b)}, {ctPct(step.ch)}) is that counting change, not new demand{step.prior ? <>; for scale, {ctYM(step.prior.month)} was {ctPct(step.prior.ch)} on {ctYM(step.prior.before)}</> : null}.</>}
              {' '}SARIMA and Prophet carry each method change inside the training window and the electrification as a step input, so they do not read a step as growth; seasonal naive and Chronos-1 run univariate and cannot.
            </div>
          )}
        </Reveal>

        <div className="results-grid" style={{ marginTop:24 }}>
          <Reveal className="card chart-card">
            <div className="chart-head">
              <div>
                <h3>Backtest on a held-out half-year{fc ? ` · ${name(fcKey)}` : ''}</h3>
                <p>{fc && fcSpan
                  ? `${fcSpan.range}, the test window. ${name(fcKey)} (lowest WAPE there) was fit on data through ${ctYM(fc.fit_through)} and compared with the ${fcRows.length} months Caltrain has since published. These months are past: this tests the model, it is not a forecast of the future.`
                  : loading ? 'Loading…' : 'caltrain_forecast.json could not be used.'}</p>
              </div>
            </div>
            {fc && <CaltrainForecastChart forecast={fc} series={series} />}
            {fcCell && (
              <p className="text-muted" style={{ fontSize:12, margin:0 }}>
                WAPE {f2(fcCell.wape)} over {fcCell.n} months.{thinNote ? ` ${thinNote}` : ''}
                {fcHits != null && ` Its own P10–P90 band held ${fcHits} of ${fcCell.n} months (${Math.round(fcCell.coverage_own_band)}%, against a nominal 80%), uncalibrated: with ${fcCell.n} months that is a rough check, not a coverage estimate.`}
              </p>
            )}
          </Reveal>

          <Reveal delay="1" className="card chart-card ct-win-card">
            <div className="chart-head">
              <div>
                <h3>Every window, every model</h3>
                <p>{lbOk
                  ? (winners.length === 1 && admitted.length
                    ? `${name(winners[0])} has the lowest WAPE in ${admitted.length === 2 ? 'both' : `all ${ctWord(admitted.length)}`} admitted window${admitted.length > 1 ? 's' : ''} (${admitted.map(w => `${winLabel(w)}: ${f2(cell[w.window] && cell[w.window][winners[0]] && cell[w.window][winners[0]].wape)}`).join('; ')}).`
                    : `Lowest WAPE by window: ${admitted.map(w => `${winLabel(w)}, ${name(bestIn[w.window])}`).join('; ')}.`)
                  : loading ? 'Loading…' : 'caltrain_leaderboard.json could not be used.'}</p>
              </div>
            </div>
            {lbOk && (
              <div className="ct-scroll">
                <table className="why-windows ct-win">
                  <thead><tr>
                    <SortTh k="model" s={ws}>Model · WAPE</SortTh>
                    {tableWins.map(w => (
                      <SortTh key={w.window} k={w.window} s={ws} className="r" sub={<span className="wid">{w.window} · {roleLabel(w)}</span>}>
                        {winLabel(w)}
                      </SortTh>
                    ))}
                  </tr></thead>
                  <tbody>
                    {winSorted.map(k => (
                      <tr key={k} className={hl && k === hl ? 'hl' : ''}>
                        <td className="model"><ModelBtn k={k}>{name(k)}</ModelBtn></td>
                        {tableWins.map(w => {
                          const r = cell[w.window][k];
                          return (
                            <td key={w.window} className={`num${bestIn[w.window] === k ? ' win' : ''}`}>
                              {!r ? '—' : scored(r) ? <>
                                <b>{f2(r.wape)}</b>
                                <span className="sub">{typeof r.coverage_own_band === 'number' ? `cov ${Math.round(r.coverage_own_band)}%` : ' '}</span>
                              </> : <span className="ct-na">{r.status}</span>}
                            </td>
                          );
                        })}
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
            {lbOk && rejected.length > 0 && (
              <div className="ct-rej">
                <p><b>Why {ctWord(rejected.length)} of the {ctWord(windows.length)} half-years are not scored.</b> A window is admitted only with enough history before its cutoff, complete actuals, and enough training months for every step it contains; a window that fails is reported, never padded back in.</p>
                <ul>
                  {rejected.map(w => <li key={w.window}><b>{w.window}</b> ({winLabel(w)}): {ctReason(w.reason)}.</li>)}
                </ul>
              </div>
            )}
            {lbOk && (
              <p className="text-muted" style={{ fontSize:12, margin:0 }}>
                Windows run newest first; the lowest WAPE in each scored window is shaded; “cov” is the model's own P10–P90 band (nominal 80%), uncalibrated. {testW ? `${testW.window} is the test window, scored once; ` : ''}model choices were fixed before it was scored. Click a heading to sort; click a model to highlight it here and in the BART tables above.
                {typeof lb.source === 'string' ? ` Source: ${lb.source}${typeof lb.generated_by === 'string' ? ` (${lb.generated_by})` : ''}.` : ''}
              </p>
            )}
          </Reveal>
        </div>

        <Reveal className="card bench" style={{ marginTop:24 }}>
          <div className="ct-st-head">
            <h3>Average mid-week boardings by station</h3>
            <p>Boardings by origin station on an average Tuesday–Thursday, from Caltrain's annual reports. Shown as published; not modelled.</p>
            {years.length > 0 && (
              <ul className="ct-caveats">
                {counts.map(fy => <li key={`c${fy}`}><b>{yHead(fy)}</b> is the {yPeriod(fy)}, an onboard passenger count, not a fiscal-year average. {estimates.length ? `${estimates.map(yHead).join(', ').replace(/, ([^,]*)$/, ' and $1')} are Caltrain's fare-media model estimates.` : ''}</li>)}
                {partial.map(fy => <li key={`p${fy}`}><b>{yHead(fy)}</b> covers {ctSpan(yInfo[fy].first_month, yInfo[fy].last_month).range} only ({ctMonths(yInfo[fy].first_month, yInfo[fy].last_month)} months), so it is not comparable to a full year.</li>)}
                {missingFy.length > 0 && <li><b>Caltrain published no station figures for {fyRange(missingFy)}</b>, so those years are absent, not zero.</li>}
                {stNotes.map(n => <li key={`n${n.station}${n.fy}`}><b>{n.station}, {yHead(n.fy)}</b>{n.ch != null ? ` (${ctPct(n.ch)} on ${yHead(n.prevFy)})` : ''}: {n.text} from {ctYM(n.from)} to {ctYM(n.to)}. Marked † in the table.</li>)}
              </ul>
            )}
          </div>
          <div className="ct-scroll">
            <table className="ct-st">
              <thead><tr>
                <SortTh k="station" s={ss}>Station</SortTh>
                {years.map(fy => (
                  <SortTh key={fy} k={fy} s={ss} className="r" sub={<span className="wid">{yPeriod(fy)}</span>}>{yHead(fy)}</SortTh>
                ))}
              </tr></thead>
              <tbody>
                {stSorted.map(s => (
                  <tr key={s}>
                    <td className="model">{s}{stNotes.filter(n => n.station === s).map(n => (
                      <span key={n.fy} className="ct-rownote">† {yHead(n.fy)}{n.ch != null ? ` ${ctPct(n.ch)}` : ''}: {n.text}, {ctYM(n.from)}–{ctYM(n.to)}</span>
                    ))}</td>
                    {years.map(fy => {
                      const mark = stNotes.some(n => n.station === s && n.fy === fy);
                      return <td key={fy} className="num">{fmtInt(val[s][fy])}{mark && <sup className="ct-dag" title="See the note under the station name">†</sup>}</td>;
                    })}
                  </tr>
                ))}
                {!stRes && <tr><td colSpan={years.length + 1} style={{ textAlign:'center', color:'var(--ink-muted)' }}>Loading…</td></tr>}
              </tbody>
            </table>
          </div>
        </Reveal>
      </div>
    </section>
  );
};

/* ── EDA Visualizations ────────────────────────────────────────── */
// PNGs and captions come from transit_eda/notebooks/eda_complete.ipynb. When the
// notebook is rerun, its last cell fails unless each caption below (and EDA_NOTE)
// matches its own output exactly, under the same file. Edit captions there, not here.
const EDA_PLOTS = [
  { file:'01_ridership_levels.png', tab:'Network level', title:'Network Total Trips per month, 2019 and 2022–2025',
    desc:'Total Trips per month, summed over all 50 stations. Yearly totals as a share of 2019: 2022 35.0%, 2023 40.5%, 2024 43.1%, 2025 47.3%, rising every year. Berryessa/North San José and Milpitas record 0 trips in 2019; over the other 48 stations 2025 is 46.5% of 2019. The store has no rows for 2020 or 2021, so the line breaks there: the fall between 2019 and 2022 is not observed month by month.' },
  { file:'02_monthly_seasonality.png', tab:'Seasonality', title:'Seasonal index by month and year',
    desc:'Each cell is one month of network Total Trips divided by the mean monthly total of the same year. In all 5 years December, January and February are below 1 and August, September and October are above 1, also after dividing by the days in each month. Leaving out 2022, the December to February cells run from 0.84 to 0.97 and the August to October cells from 1.01 to 1.15. The 2022 row spans 0.64 (January) to 1.19 (September), the widest of the five years, partly from growth during 2022: January 2023 was 51.4% above January 2022, December 2023 only 9.8% above December 2022.' },
  { file:'03_station_ranking.png', tab:'Station ranking', title:'Station ranking, 2022–2025 vs 2019',
    desc:'Median monthly Total Trips per station over 2022 to 2025 (bars, top 20 of 50) and in 2019 (circles). Embarcadero (349k), Powell St. (327k) and Montgomery St. (287k) lead. Montgomery St. had the highest 2019 median (974k). The four busiest stations carry 29.2% of all 2022 to 2025 trips.' },
  { file:'04_data_coverage.png', tab:'Data coverage', title:'Data coverage by month',
    desc:'Each column is one month from January 2019 to December 2025: the committed store that every result on this page uses. All 50 stations have a row in each of its 60 months (2019 and 2022–2025); the 24 months of 2020 and 2021 are not in it. The live API reads a newer copy of the store that also has January to November 2026. Berryessa/North San José (BE) and Milpitas (ML) record 0 trips in every 2019 month. Weather is filled for every month in the store. The Sharks schedule files run from 2019-09-17 to 2025-12-31, so the game flags for the 8 store months outside that window (January to August 2019) are unknown (no game data), not observed zeros.' },
];
const EDA_NOTE = 'No weather or Sharks-game plot. Comparing each month with the same month a year earlier, for the 3 pairs of consecutive years with both (2022 to 2023, 2023 to 2024, 2024 to 2025), the correlation of growth with extra rain is +0.82, -0.27, +0.26 and with extra home games -0.05, +0.41, +0.20. Neither keeps one sign across the pairs, and each value rests on 12 months, so neither is plotted (notebook section 5). Hourly, day-of-week and game-night views need hourly or daily rows; the store has one row per station per month (section 6).';

const EDAViz = () => {
  const [active, setActive] = React.useState(0);
  const plot = EDA_PLOTS[active];
  return (
    <section id="eda" style={{ background:'var(--bg)' }}>
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Exploratory Analysis</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>Patterns in the data.</h2>
            <p className="lede" style={{ maxWidth:'60ch' }}>Four views of the feature store at its own grain, one row per station per month: the 2019 and 2022–2025 levels, seasonality, the station ranking and the gaps. Each caption is written by the EDA notebook (<code style={{ overflowWrap:'anywhere' }}>transit_eda/notebooks/eda_complete.ipynb</code>) from numbers it prints.</p>
          </div></Reveal>
        </div>
        <div className="chip-grp" role="tablist" aria-label="EDA plots" style={{ marginTop:32, flexWrap:'wrap' }}>
          {EDA_PLOTS.map((p, i) => (
            <button key={p.file} role="tab" aria-selected={i === active}
              className={i === active ? 'on' : ''} onClick={() => setActive(i)}>{p.tab}</button>
          ))}
        </div>
        <Reveal key={active}>
          <div className="card" style={{ padding:0, overflow:'hidden', marginTop:16 }}>
            <img src={`data/eda_plots/${plot.file}`} alt={plot.title}
              style={{ width:'100%', display:'block', background:'#fff' }} />
            <div style={{ padding:'16px 20px' }}>
              <h4 style={{ margin:0 }}>{plot.title}</h4>
              <p style={{ margin:'6px 0 0', color:'var(--ink-muted)', fontSize:14 }}>{plot.desc}</p>
            </div>
          </div>
        </Reveal>
        <p style={{ marginTop:16, color:'var(--ink-muted)', fontSize:13, maxWidth:'80ch' }}>{EDA_NOTE}</p>
      </div>
    </section>
  );
};

/* ── About + Resources ─────────────────────────────────────────── */
const About = () => (
  <section id="about" style={{ background:'var(--bg-muted)' }}>
    <div className="wrap">
      <div className="about">
        <Reveal>
          <div className="avatar">
            <div className="initials">DS</div>
          </div>
        </Reveal>
        <Reveal delay="1">
          <div className="eyebrow"><span className="pip" /> About the author</div>
          <div style={{ height: 18 }} />
          <h2>Dhruv Punit Shah.</h2>
          <div style={{ height: 14 }} />
          <p className="lede">
            Senior in Computer Science at San José State University.
            Interested in applied ML for transportation and infrastructure, time-series forecasting,
            and the gap between a "good" validation MAPE and a model that anyone actually trusts at
            a Wednesday-morning service-planning meeting.
          </p>
          <div className="links">
            <a className="btn btn-secondary" href="https://github.com/Dhruv-cs50/transit-demand-forecasting" target="_blank" rel="noopener noreferrer"><I.github /> github.com/Dhruv-cs50</a>
            <a className="btn btn-secondary" href="https://www.linkedin.com/in/dhruv-shah911/" target="_blank" rel="noopener noreferrer">LinkedIn <I.arrowOut /></a>
            <a className="btn btn-ghost" href="mailto:dhruv.shah@sjsu.edu">dhruv.shah@sjsu.edu</a>
          </div>
        </Reveal>
      </div>
      <div style={{ height: 64 }} />
      <div className="section-h">
        <Reveal><div className="eyebrow"><span className="pip" /> Resources</div></Reveal>
        <Reveal delay="1"><h2 style={{ fontSize: 32 }}>Read deeper.</h2></Reveal>
      </div>
      <div className="res">
        {[
          { lbl:'Repo · GitHub', t:'Source code', d:'Pipeline scripts, the benchmark runner (SARIMA, Prophet, seasonal naive, Chronos-1 zero-shot) and this website.', href:'https://github.com/Dhruv-cs50/transit-demand-forecasting' },
          { lbl:'Notebook', t:'Exploratory analysis', d:'Network levels, seasonality, station ranking and data coverage, plotted from the current feature store (rebuilt 28 October 2026).', href:'https://github.com/Dhruv-cs50/transit-demand-forecasting/blob/final/pa5/transit_eda/notebooks/eda_complete.ipynb' },
          { lbl:'BART OD ridership', t:'Dataset · BART OD', d:'Public BART origin-destination monthly ridership data from BART.gov.', href:'https://www.bart.gov/about/reports/ridership' },
          { lbl:'Open-Meteo weather', t:'Dataset · Open-Meteo', d:'Free historical weather API. The feature store holds its monthly aggregates for 2019 and 2022–2025, and the cloud ingest job fetches it daily; no ranked model uses it.', href:'https://open-meteo.com' },
        ].map((r,i) => (
          <Reveal key={i} delay={(i%3)+1}>
            <a href={r.href} target={r.href !== '#' ? '_blank' : undefined} rel="noopener noreferrer">
              <span className="lbl">{r.lbl}</span>
              <h4>{r.t} <span className="arr"><I.arrowOut /></span></h4>
              <p>{r.d}</p>
            </a>
          </Reveal>
        ))}
      </div>
    </div>
  </section>
);

const Footer = () => (
  <footer>
    <div className="wrap ftr">
      <div className="left">
        <span className="dot" />
        <small>TransitForecast · CS 163 Senior Project · San José State University · © 2026 Dhruv Shah</small>
      </div>
      <small className="text-muted">Built with React, Chronos-1 (chronos-t5-small), Prophet, SARIMA, and a great deal of caffeine.</small>
    </div>
  </footer>
);

/* ── BART Forecast Section (real model outputs) ─────────────────── */
const API_BASE = 'https://transit-api-308878596074.us-west2.run.app';

const BARTForecasts = () => {
  // Each file's load result is kept, so a failed fetch is told apart from a
  // file that loaded and is empty.
  // SARIMA is the default; the toggle switches between the four models.
  const [fcModel, setFcModel] = React.useState('sarima');
  const FC = FC_MODELS[fcModel];
  const fcRes   = useFcFiles()[fcModel];
  const acRes   = useSiteData('ridership_actuals.json');
  const cmpRes  = useSiteData('model_comparison.json');
  const metaRes = useSiteData('stations_meta.json');
  const loading = !fcRes || !acRes || !cmpRes || !metaRes;
  const forecasts  = siteRows(fcRes).filter(r => r && typeof r.month === 'string');
  const actuals    = siteRows(acRes).filter(r => r && typeof r.month === 'string');
  const comparison = siteRows(cmpRes).filter(Boolean);
  // The model the leaderboard ranks first; labelled on its toggle button.
  const bestRow = comparison.filter(r => typeof r.WAPE_pct === 'number').reduce((a, b) => (!a || b.WAPE_pct < a.WAPE_pct ? b : a), null);
  const bestModelKey = bestRow ? modelKey(bestRow.model) : null;
  const meta       = siteRows(metaRes).filter(m => m && m.bart_id);
  const fcFailed = siteFailed(fcRes);
  const acFailed = siteFailed(acRes);
  const [station, setStation]     = React.useState('EM');
  const [liveData, setLiveData]   = React.useState(null);
  const [liveFetching, setLiveFetching] = React.useState(false);
  const [liveError, setLiveError] = React.useState(null);
  const [liveHealth, setLiveHealth] = React.useState(null);

  // `id` is BART's two-letter station code, the feature store's station_id.
  // The same code filters the static data/*.json exports and is sent to the
  // live /forecast API.
  const KEY_STATIONS = [
    { id:'EM', name:'Embarcadero' },
    { id:'MT', name:'Montgomery St' },
    { id:'12', name:'12th St Oakland' },
    { id:'BE', name:'Berryessa' },
    { id:'FM', name:'Fremont' },
  ];

  // Each live request gets a sequence number; changing station bumps it, so a
  // response (or error) for a previously selected station is dropped.
  const liveReq = React.useRef(0);
  const fetchLive = () => {
    const reqId = ++liveReq.current;
    setLiveFetching(true);
    setLiveError(null);
    setLiveHealth(null);
    // /health says how far the store reaches, i.e. what the forecast is "from".
    // Its failure only drops the caption; the forecast itself does not wait on it.
    fetch(`${API_BASE}/health`, { signal: AbortSignal.timeout(45000) })
      .then(r => r.ok ? r.json() : null).catch(() => null)
      .then(h => { if (reqId === liveReq.current) setLiveHealth(h || { unavailable: true }); });
    fetch(`${API_BASE}/forecast`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ station_id: station, horizon_hours: 6 }),
      signal: AbortSignal.timeout(45000),  // a cold Cloud Run start can take 30 s
    })
      .then(r => r.ok ? r.json() : r.json().then(e => Promise.reject(e.detail || 'API error')))
      .then(data => { if (reqId !== liveReq.current) return; setLiveData(data); setLiveFetching(false); })
      .catch(err => { if (reqId !== liveReq.current) return; setLiveError(String(err)); setLiveFetching(false); });
  };

  React.useEffect(() => {
    liveReq.current++;
    setLiveData(null); setLiveError(null); setLiveFetching(false); setLiveHealth(null);
  }, [station]);

  // "Forecast from data through {month}" — the store's last month, from /health.
  const lastMonth = liveHealth && typeof liveHealth.store_last_month === 'string' ? monthSpan([{ month: liveHealth.store_last_month }]) : null;
  const storeSrc = liveHealth && typeof liveHealth.store_source === 'string' && liveHealth.store_source
    ? ` · feature store: ${liveHealth.store_source}${typeof liveHealth.store_run_id === 'string' && liveHealth.store_run_id ? `, run ${liveHealth.store_run_id}` : ''}` : '';
  const liveOrigin = lastMonth ? `Forecast from data through ${lastMonth.range}${storeSrc}`
    : liveHealth ? 'Forecast origin unavailable (/health did not report the store\'s last month)'
    : 'Reading the forecast origin from /health…';

  const metaById = {};
  meta.forEach(m => { metaById[m.bart_id] = m; });
  const nameFor = id => metaById[id]?.station_name || KEY_STATIONS.find(s => s.id === id)?.name || id;
  const stationOptions = meta
    .map(m => ({ id: m.bart_id, name: m.station_name || m.bart_id }))
    .sort((a, b) => a.name.localeCompare(b.name));

  const stationActuals = actuals
    .filter(r => r.station_id === station && r.ridership != null)
    .sort((a, b) => a.month.localeCompare(b.month));

  const stationForecasts = forecasts
    .filter(r => r.station_id === station)
    .sort((a, b) => a.month.localeCompare(b.month));

  // One row per month: the 12 actual months before the first forecast month,
  // then each forecast month with its actual (if any) beside P10/P50/P90.
  // A station with no forecasts shows its last 12 actual months.
  const actualByMonth = {};
  stationActuals.forEach(r => { actualByMonth[r.month] = r.ridership; });
  const firstFc = stationForecasts[0]?.month;
  const tableRows = firstFc
    ? [
        ...stationActuals.filter(r => r.month < firstFc).slice(-12)
          .map(r => ({ month: r.month, actual: r.ridership, fc: null })),
        ...stationForecasts.map(f => ({ month: f.month, actual: actualByMonth[f.month] ?? null, fc: f })),
      ]
    : stationActuals.slice(-12).map(r => ({ month: r.month, actual: r.ridership, fc: null }));

  const fmt = n => n >= 1e6
    ? (n/1e6).toFixed(2)+'M'
    : n >= 1e3 ? (n/1e3).toFixed(0)+'k' : String(n);

  const maxRiders = Math.max(
    ...tableRows.map(r => r.actual || 0),
    ...tableRows.map(r => (r.fc && r.fc.p90) || 0),
    1
  );

  // Every month and year named in the copy comes from the data: the forecast
  // months from forecasts.json (first to last; "through" is the month before
  // the first), the actuals' years from ridership_actuals.json.
  const fcSpan = monthSpan(forecasts);
  const fcRange = fcSpan ? fcSpan.range : null;
  const fcThrough = fcSpan ? fcSpan.through : null;
  const fcCount = fcSpan ? fcSpan.count : 0;
  const acYears = yearSpan(actuals.filter(r => r.ridership != null));
  // "Scored in the model comparison below" only when that comparison has the
  // Chronos row these forecasts were scored as (see scoredForecasts).
  const fcScored = scoredForecasts(fcRes, cmpRes, FC.rowPrefix);
  const split = comparisonSplit(fcRes, cmpRes);
  const reloadHint = fcFailed || acFailed ? ' Reload the page to try again.' : '';

  const forecastSentence = fcFailed
    ? `The forecast export (${FC.file}) could not be loaded${acFailed ? '.' : ', so the table shows actual ridership only.'}`
    : fcRange
      ? `Static export (${FC.file}) of ${FC.full || FC.short} P10/P50/P90 monthly ridership for ${fcRange}, forecast from data through ${fcThrough}${fcScored ? ': the predictions scored in the model comparison below.' : '.'}`
      : `No forecasts are published in the static export (${FC.file})${acFailed ? '.' : ', so the table shows actual ridership only.'}`;
  const actualsSentence = acFailed
    ? 'The actual ridership (ridership_actuals.json) could not be loaded, so no actuals are shown.'
    : acYears
      ? `Actuals are BART monthly Total Trips boardings per entry station, ${acYears}.`
      : 'No actual ridership is published (ridership_actuals.json).';
  const tableNote = fcRange
    ? acFailed
      ? `▶ Forecast months (${fcRange}, forecast from data through ${fcThrough}) shown in blue with P10/P50/P90. Bars sized by P50 (coral).`
      : `▶ Forecast months (${fcRange}, forecast from data through ${fcThrough}) shown in blue, each with its actual riders beside P10/P50/P90. Bars sized by ridership volume: blue = actual, coral = P50.`
    : fcFailed
      ? `Forecasts could not be loaded (${FC.file}), so ${acFailed ? 'there is nothing to show' : 'the table shows the last 12 actual months. Bars sized by ridership volume'}.`
      : `No forecasts are published, so the table shows the last 12 actual months. Bars sized by ridership volume.`;
  const actualsNote = acFailed
    ? 'Actuals could not be loaded (ridership_actuals.json).'
    : acYears
      ? `Actuals are BART monthly Total Trips boardings per entry station (ridership_actuals.json: ${acYears}).`
      : 'No actuals are published (ridership_actuals.json).';

  // Which band P10/P90 is (bandKind, above Results). A coverage figure is
  // shown only when the comparison scored these forecasts (fcScored) and its
  // Chronos leaderboard row carries the same label, so the number always
  // scores the band on screen; it scores the forecast months (fcRange), and
  // the comparison word follows the number. Without it, a split-conformal
  // band still gets the "not validated" caveat.
  const band = bandKind(forecasts);
  const bandRow = fcScored && band.label && comparison.find(r =>
    r && String(r.model || '').startsWith(FC.rowPrefix) && r.Interval_method === band.label
    && typeof r.Coverage_pct === 'number' && isFinite(r.Coverage_pct));
  const bandCov = bandRow ? Math.round(bandRow.Coverage_pct * 10) / 10 : null;
  const bandCoverage = bandRow
    ? ` Over ${fcRange} it held the actual ridership in ${bandCov.toFixed(1)}% of station-months, `
      + `${bandCov < 80 ? 'short of' : bandCov > 80 ? 'above' : 'matching'} the 80% it aims for.`
    : '';
  const bandNote = band.conformal
    ? `The P10–P90 range is set from the model's errors on ${BAND_FIT_WINDOW}`
      + (bandCoverage ? `.${bandCoverage}` : ', but it is not a validated 80% interval.')
    : band.shifted
      ? `The P10–P90 range is re-centred on the model's recent errors (forecasts made ${BAND_POOL_WINDOW}, `
        + `scored on actuals through Jun 2025)`
        + (bandCoverage ? `.${bandCoverage}` : ', but it is not a validated 80% interval.')
    : band.rolling
      ? `The P10–P90 range is set from the model's recent errors on data through ${BAND_FIT_END}`
        + (bandCoverage ? `.${bandCoverage}` : ', but it is not a validated 80% interval.')
    : band.widthFactor
      ? `P10–P90 is the model's own band narrowed by one width factor, k = ${band.widthFactor.k.toFixed(2)}, fitted on 2024-H2 to 2025-H2.`
        + (bandRow ? ` Over ${fcRange}, one of those windows (so in-sample), it held the actual ridership in ${bandCov.toFixed(1)}% of station-months.` : '')
        + ` On the frozen Jan–Jun 2026 forecast, which played no part in choosing k, it held ${band.widthFactor.validation.toFixed(1)}%.`
    : band.rawReason
      ? `P10/P90 is the model's own band (${band.rawReason}), not a validated 80% interval.${bandCoverage}`
      : band.labelled
        ? 'P10/P90 has no single recognised band label, so it is not a validated 80% interval.'
        : "P10/P90 is the model's own band, not a validated 80% interval.";

  return (
    <section id="bart-data" style={{ background:'var(--bg-muted)', padding:'80px 0' }}>
      <div className="wrap">
        <div className="section-h">
          <Reveal><div className="eyebrow"><span className="pip" /> Real BART Data</div></Reveal>
          <Reveal delay="1"><div className="row">
            <h2>{loading ? 'Model outputs — 50 stations.'
              : fcFailed ? 'Model outputs — 50 stations, forecasts unavailable.'
              : fcCount ? `Model outputs — 50 stations, ${fcCount}-month forecast.`
              : 'Model outputs — 50 stations, no forecasts published.'}</h2>
            <p className="lede" style={{ maxWidth:'52ch' }}>
              {loading
                ? `Loading the static export (${FC.file}) of ${FC.full || FC.short} forecasts…`
                : `${forecastSentence}${!fcFailed && fcRange ? ` ${bandNote}` : ''} ${actualsSentence}${reloadHint}`}
              {' '}The button below requests a forecast from the Cloud Run API{band.widthFactor ? `, which serves the same band as this page: SARIMA's own band narrowed by k = ${band.widthFactor.k.toFixed(2)}, with the unnarrowed values in p10_raw/p90_raw` : ''}.
            </p>
          </div></Reveal>
        </div>

        <Reveal className="card" style={{ padding:'24px', marginBottom:24 }}>
          <div role="group" aria-label="Forecast model" style={{ display:'flex', gap:8, flexWrap:'wrap', marginBottom:14, alignItems:'center', fontSize:13 }}>
            <span style={{ color:'var(--ink-muted)' }}>Forecasts from:</span>
            {FC_ORDER.map(k => FC_MODELS[k]).map(m => (
              <button key={m.key}
                onClick={() => setFcModel(m.key)}
                style={{
                  padding:'5px 12px', borderRadius:6, border:'1.5px solid var(--line)',
                  background: fcModel===m.key ? 'var(--primary)' : 'transparent',
                  color: fcModel===m.key ? 'var(--bg)' : 'var(--ink)',
                  cursor:'pointer', fontSize:13, fontWeight:500,
                }}>
                {m.short}{m.key===bestModelKey ? ' (lowest WAPE)' : ''}
              </button>
            ))}
          </div>
          <div style={{ display:'flex', gap:12, flexWrap:'wrap', marginBottom:20, alignItems:'center' }}>
            {KEY_STATIONS.map(s => (
              <button key={s.id}
                onClick={() => setStation(s.id)}
                style={{
                  padding:'6px 14px', borderRadius:6, border:'1.5px solid var(--line)',
                  background: station===s.id ? 'var(--primary)' : 'transparent',
                  color: station===s.id ? 'var(--bg)' : 'var(--ink)',
                  cursor:'pointer', fontSize:13, fontWeight:500,
                }}>
                {metaById[s.id]?.station_name || s.name}
              </button>
            ))}
            {stationOptions.length > 0 && (
              <select
                aria-label="All stations"
                value={station}
                onChange={e => setStation(e.target.value)}
                style={{
                  padding:'6px 10px', borderRadius:6, border:'1.5px solid var(--line)',
                  background:'var(--bg-elev)', color:'var(--ink)', fontSize:13, fontFamily:'inherit',
                }}>
                {stationOptions.map(o => (
                  <option key={o.id} value={o.id}>{o.name} ({o.id})</option>
                ))}
              </select>
            )}
            <button
              onClick={fetchLive}
              disabled={liveFetching}
              style={{
                marginLeft:'auto', padding:'6px 16px', borderRadius:6,
                border:'1.5px solid var(--accent)', background: liveFetching ? 'var(--bg-muted)' : 'var(--accent)',
                color: liveFetching ? 'var(--ink-muted)' : 'var(--bg)', cursor: liveFetching ? 'default' : 'pointer', fontSize:13, fontWeight:600,
                opacity: liveFetching ? 0.7 : 1,
              }}>
              {liveFetching ? 'Calling API… (cold start: up to 45 s)' : '⚡ Fetch Live from API'}
            </button>
          </div>

          {liveError && (
            <div style={{ marginBottom:16, padding:'10px 14px', borderRadius:8, background:'color-mix(in oklab, var(--accent) 12%, transparent)', color:'var(--accent)', fontSize:13 }}>
              API error: {liveError}
            </div>
          )}
          {liveData && (
            <div style={{ marginBottom:20, padding:'14px 16px', borderRadius:8, background:'color-mix(in oklab, var(--primary) 7%, transparent)', border:'1px solid color-mix(in oklab, var(--primary) 20%, transparent)' }}>
              <div style={{ fontSize:12, color:'var(--primary)', fontWeight:700, marginBottom:8, letterSpacing:'.04em', textTransform:'uppercase' }}>
                ⚡ Live Cloud Run Response — {nameFor(station)} · {typeof liveData.model === 'string' && liveData.model ? liveData.model : 'model not reported'}
              </div>
              <div style={{ fontSize:12, color:'var(--ink-muted)', marginBottom:8 }}>
                {liveOrigin}
              </div>
              <div style={{ display:'flex', gap:24, flexWrap:'wrap' }}>
                {(liveData.forecasts || []).map(f => (
                  <div key={f.timestamp || f.date} style={{ fontSize:13 }}>
                    <div style={{ color:'var(--ink-muted)', fontSize:11, marginBottom:2 }}>{(f.timestamp || f.date || '').slice(0,7)}</div>
                    <div><span style={{ color:'var(--accent)' }}>P10 </span><b style={{ fontFamily:'var(--mono)' }}>{f.p10 != null ? fmt(f.p10) : '—'}</b></div>
                    <div><span style={{ color:'var(--primary)' }}>P50 </span><b style={{ fontFamily:'var(--mono)', fontWeight:700 }}>{f.p50 != null ? fmt(f.p50) : '—'}</b></div>
                    <div><span style={{ color:'var(--accent)' }}>P90 </span><b style={{ fontFamily:'var(--mono)' }}>{f.p90 != null ? fmt(f.p90) : '—'}</b></div>
                  </div>
                ))}
              </div>
              <div style={{ marginTop:10, fontSize:12, color:'var(--ink-muted)' }}>
                {typeof liveData.interval?.description === 'string' && liveData.interval.description.trim()
                  ? liveData.interval.description.trim()
                  : 'P10/P90: band not labelled by this API version; not a validated 80% interval.'}
                {typeof liveData.interval?.label === 'string' && liveData.interval.label ? ` (band: ${liveData.interval.label})` : ''}
              </div>
            </div>
          )}

          {loading ? (
            <div style={{ textAlign:'center', color:'var(--ink-muted)', padding:40 }}>Loading forecast data…</div>
          ) : (
            <div style={{ overflowX:'auto' }}>
              <table style={{ width:'100%', fontSize:13, borderCollapse:'collapse' }}>
                <thead>
                  <tr style={{ borderBottom:'1px solid var(--line)' }}>
                    <th style={{ textAlign:'left', padding:'6px 10px', color:'var(--ink-muted)' }}>Month</th>
                    <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--ink-muted)' }}>Actual Riders</th>
                    <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--accent)' }}>{FC.short} P10</th>
                    <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--primary)' }}>{FC.short} P50</th>
                    <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--accent)' }}>{FC.short} P90</th>
                    <th style={{ padding:'6px 10px' }}></th>
                  </tr>
                </thead>
                <tbody>
                  {tableRows.map(row => row.fc ? (
                    <tr key={row.month} style={{ borderBottom:'1px solid var(--line)', background:'color-mix(in oklab, var(--primary) 4%, transparent)' }}>
                      <td style={{ padding:'5px 10px', fontFamily:'var(--mono)', fontSize:12, color:'var(--primary)' }}>{row.month} ▶</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', fontWeight:600, color: row.actual != null ? 'var(--ink)' : 'var(--ink-muted)' }}>{row.actual != null ? fmt(row.actual) : '—'}</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', color:'var(--accent)', fontFamily:'var(--mono)' }}>{row.fc.p10 != null ? fmt(row.fc.p10) : '—'}</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', color:'var(--primary)', fontWeight:700, fontFamily:'var(--mono)' }}>{row.fc.p50 != null ? fmt(row.fc.p50) : '—'}</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', color:'var(--accent)', fontFamily:'var(--mono)' }}>{row.fc.p90 != null ? fmt(row.fc.p90) : '—'}</td>
                      <td style={{ padding:'5px 10px' }}>
                        {row.actual != null && (
                          <div style={{ background:'var(--primary)', opacity:0.15+0.6*(row.actual/maxRiders), height:6, borderRadius:3, width: `${Math.round(100*row.actual/maxRiders)}%`, minWidth:4, marginBottom:2 }} />
                        )}
                        <div style={{ background:'var(--accent)', opacity:0.7, height:6, borderRadius:3, width: `${Math.round(100*(row.fc.p50||0)/maxRiders)}%`, minWidth:4 }} />
                      </td>
                    </tr>
                  ) : (
                    <tr key={row.month} style={{ borderBottom:'1px solid var(--line)', opacity: row.month >= '2022' ? 1 : 0.65 }}>
                      <td style={{ padding:'5px 10px', fontFamily:'var(--mono)', fontSize:12 }}>{row.month}</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', fontWeight:600 }}>{fmt(row.actual)}</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', color:'var(--ink-muted)' }}>—</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', color:'var(--ink-muted)' }}>—</td>
                      <td style={{ textAlign:'right', padding:'5px 10px', color:'var(--ink-muted)' }}>—</td>
                      <td style={{ padding:'5px 10px' }}>
                        <div style={{ background:'var(--primary)', opacity:0.15+0.6*(row.actual/maxRiders), height:6, borderRadius:3, width: `${Math.round(100*row.actual/maxRiders)}%`, minWidth:4 }} />
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
              {tableRows.length === 0 && (
                <div style={{ textAlign:'center', color:'var(--ink-muted)', padding:'24px 10px', fontSize:13 }}>
                  No ridership or forecasts to show for {nameFor(station)}.
                </div>
              )}
              <div style={{ marginTop:12, fontSize:12, color:'var(--ink-muted)' }}>
                {tableNote}{' '}{actualsNote}{reloadHint}
              </div>
            </div>
          )}
        </Reveal>

        {comparison.length > 0 && (
          <Reveal className="card" style={{ padding:'24px' }}>
            <h3 style={{ fontSize:16, marginBottom:16 }}>Model comparison — {split ? split.label : 'held-out split'}{split && split.stations ? `, ${split.stations} stations` : ''}</h3>
            <div style={{ overflowX:'auto' }}>
            <table style={{ width:'100%', fontSize:13, borderCollapse:'collapse' }}>
              <thead>
                <tr style={{ borderBottom:'1px solid var(--line)' }}>
                  <th style={{ textAlign:'left', padding:'6px 10px', color:'var(--ink-muted)' }}>Model</th>
                  <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--ink-muted)' }}>MAPE %</th>
                  <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--ink-muted)' }}>WAPE %</th>
                  <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--ink-muted)' }}>MAE (riders)</th>
                  <th style={{ textAlign:'right', padding:'6px 10px', color:'var(--ink-muted)' }}>n</th>
                </tr>
              </thead>
              <tbody>
                {comparison.map((r, i) => (
                  <tr key={i} style={{ borderBottom:'1px solid var(--line)', background: i===0 ? 'color-mix(in oklab, var(--primary) 4%, transparent)' : 'transparent' }}>
                    <td style={{ padding:'6px 10px', fontWeight:600 }}>{r.model}</td>
                    <td style={{ textAlign:'right', padding:'6px 10px', fontFamily:'var(--mono)' }}>{r.MAPE_pct != null ? r.MAPE_pct.toFixed(1)+'%' : '—'}</td>
                    <td style={{ textAlign:'right', padding:'6px 10px', fontFamily:'var(--mono)' }}>{r.WAPE_pct != null ? r.WAPE_pct.toFixed(1)+'%' : '—'}</td>
                    <td style={{ textAlign:'right', padding:'6px 10px', fontFamily:'var(--mono)' }}>{r.MAE != null ? fmtK(r.MAE) : '—'}</td>
                    <td style={{ textAlign:'right', padding:'6px 10px', color:'var(--ink-muted)' }}>{r.n_predictions}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            </div>
          </Reveal>
        )}
      </div>
    </section>
  );
};

Object.assign(window, { Nav, Hero, AtAGlance, Method, Dataset, Results, Demo, Benchmarks, WhySarima, EDAViz, About, Footer, BARTForecasts, Caltrain, RouteAssistant });