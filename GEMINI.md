---
description: Require consulting JobPilotAi.md, checking/updating docs/JobPilot_Bug_Tracker.xlsx, and running unit tests before commit/push.
---

# JobPilot AI — Engineering & Debugging Workflow

1. **Read `JobPilotAi.md` First**: Before diving into source code, read `JobPilotAi.md` (Section 1: *Expected Outcomes & Verification Map*, Section 2: *Cloud Scheduling*, Sections 3–5: *Architecture, Modules & Logic*) to see what is expected and where to check.
2. **Check & Update `docs/JobPilot_Bug_Tracker.xlsx` First**:
   - Whenever a bug is reported, inspect `docs/JobPilot_Bug_Tracker.xlsx` first to check if it already exists, review its prior `Solution`, and understand why it broke again before implementing a fix.
   - Update `docs/JobPilot_Bug_Tracker.xlsx` with any new bug or resolution using the required format:
     - **Bug Description** (bold section titles + indented text): (1) brief description & broken functionality, (2) module, (3) layer (frontend/backend/db/etc.).
     - **Solution**: 5–10 concise bullet points.
     - **Status**: `Not resolved`, `Resolved`, `Pending`, or `In development`.
3. **Unit Tests Before Commit & Push**: Ensure unit tests cover all modules and methods, and run `pytest` + `npm run build` before committing and pushing.
4. **Keep `JobPilotAi.md` Current**: Update `JobPilotAi.md` whenever routes, tables, schedules, or core logic change.
