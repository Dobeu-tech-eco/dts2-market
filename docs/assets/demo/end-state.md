# End state: link-shortener

- rounds: 4
- clarity: 85
- threshold: 80
- thresholdSource: default
- roster: claude
- status: approved 2026-12-28
- continuedAnyway: no

## Sections

| # | section | serves component | files / area | depends on | complexity | status |
|---|---|---|---|---|---|---|
| 1 | data model | store | src/store/ | - | normal | done |
| 2 | create a short link | api | src/create/ | 1 | normal | done |
| 3 | redirect to the long link | api | src/redirect/ | 1 | normal | todo |
| 4 | rate limit | api | src/limit/ | 2 | normal | todo |

## Goal

Paste a long link, get a short one that redirects.

## Constraints

- No account needed.

## Non-goals

- Click analytics.

## Acceptance criteria

### api

- [x] a long link returns a short code
- [ ] an unknown code returns 404
- [ ] the 11th request in a minute returns 429

## Open questions
