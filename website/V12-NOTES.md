# V12 — The First Ball

V11 frontend retained, except the full-screen opening film. Original design inspired by the user's screen recording, not a copy of its artwork or assets.

- 6.4-second timeline with a short exit fade, progressive logo and word reveal, mist, projected stadium geometry, animated grass, drifting particles and floodlights.
- Canvas 2D perspective rendering, no new third-party libraries or external asset requests. Original supplied logo retained.
- Responsive portrait and landscape compositions, capped canvas resolution, skip and Escape, one automatic play per browser session, replay via landing footer, reduced motion respected, render loop stopped after exit or when the tab becomes hidden.
- Worker, app.js, logo and admin assets are unchanged from V11. Only HTML, CSS and fx.js changed. No new environment variables or migrations.

Verification: Chromium mocked frontend at 320, 390, 768 and 1440 CSS pixels; automatic completion, skip, replay, keyboard Escape, background inertness restoration and overflow checks passed; reduced motion passed. JavaScript syntax and 79 mocked SQLite/Discord security assertions passed. Session persistence, physical phone/Safari performance, live deployment and full V11 dashboard regression were not re-tested. Local HTTP browser navigation was blocked; inline mocked browser testing was used instead. Rendering is projected Canvas 2D geometry, not a photorealistic WebGL model.
