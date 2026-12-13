# Weekly intake chart — 2026-11-09

- Published static release: /opt/food-agent/static-releases/20261109-weekly-chart-v1
- Based on production source from /opt/food-agent/releases/20261102-search-food-flex-v1, with its existing branding and styles. Chat.tsx and PlanningUI.tsx were absent from the remote source snapshot and supplied from the local source; staged application and production smoke checks passed.
- Adds kcal axis, adaptive rounded ticks, horizontal grid, narrow rounded gradient bars, daily values, date/week labels, today accent, mouse/keyboard details, and explicit unrecorded/missing states.
- Existing 0 intake values remain numeric zero; missing values are never rendered as intake bars.
- Verified build/TypeScript, mixed/zero/missing/empty/small/high input cases, 390px layout, no browser JS errors; repeated chart checks using published assets. Live guest UI shows 7 dates and 0–2000 kcal ticks.
- Evidence: validation/weekly-chart/; fixture data was intercepted in browser tests and not saved to production.
- Nginx static root changed after nginx -t; backend release, API service, database and records untouched. Old assets copied forward for already-open pages.
- Rollback: restore /etc/nginx/sites-available/food-agent.pre-weekly-20261109 to /etc/nginx/sites-available/food-agent, validate nginx -t, reload nginx.
