# Local Workflow Implementation Plan

Implement the user-approved four-checkpoint local workflow: persistent jobs,
saved pipeline profiles and store assignments, executable graph routing, safe
local copy/move operations, RexArticles collection, RexResizer filtering,
manual-layout discovery, final review, and persistent history. Preserve the
current UI geometry and use a configurable local root for Yandex destinations.

Verification: the full offscreen unittest suite, Python compilation, and
`git diff --check`.
