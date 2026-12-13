# Search-assisted dishes and ingredients — 2026-11-02

- Missing requested dishes and explicitly requested ordinary ingredients use search-assisted recipe discovery.
- Evidence IDs bind generated recipes to exact retrieved URLs; harmless URL escape case/fragment changes normalize, while unsearched sources and unsafe identities remain rejected.
- Missing inventory means purchase unless the user explicitly disallows purchases. New food identities enter the allowed ingredient pool and receive separate search-assisted nutrition/price estimates with provenance labels.
- Local and staged regression suite: 127 tests passed.
- Real API replay of affected production snapshot: changed chicken breast to Yellow River carp, only one dish changed, no hard audit errors; production conversation read-only.
- Real missing ingredient check: Romanesco registered as a distinct food, searched and supplemented with estimated nutrition and price.
- Production release: /opt/food-agent/releases/20261102-search-food-flex-v1
- No database schema or user conversation changes.

