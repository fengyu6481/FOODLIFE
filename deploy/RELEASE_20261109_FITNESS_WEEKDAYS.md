# Fitness weekday layout fix — 2026-11-09

- Published: `/opt/food-agent/static-releases/20261109-fitness-weekdays-v1`.
- Based on the verified source snapshot of the currently served weekly-chart static release; only weekday CSS and button type/aria-pressed changed. Local frontend source received the same fix.
- Replaced fixed 34px circles with padded, centered, nonshrinking pills and nowrap labels. The group wraps between complete day buttons on narrow screens. Added visible keyboard focus and selected-state semantics.
- TypeScript and Vite builds passed. Staged and public assets each passed 15 combinations: widths 1920/1440/1024/390/320 and CSS zoom 80%/100%/125%. Checked single text baseline, text inside button, button inside group, and no document horizontal overflow. CSS zoom approximates browser scaling.
- Selection, deselection, Space activation, and save payload verified with intercepted API fixtures; no production user goals were modified. No browser JS errors. Screenshots and JSON evidence: `validation/fitness-weekdays/`.
- nginx config validated and reloaded; nginx and backend active. Backend and database unchanged. Previous assets retained for open pages.
- Rollback: restore `/etc/nginx/sites-available/food-agent.pre-weekdays-20261109` to `/etc/nginx/sites-available/food-agent`, run `nginx -t`, and reload nginx.
