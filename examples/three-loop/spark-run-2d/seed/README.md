# Spark Run candidate workspace

Implement the six milestones in the controller-provided SPEC.md, preserving earlier accepted behaviour. The accompanying maze.txt is immutable map data; embed it in the browser deliverable without network access.

The task's project rules already contain a bounded SPEC.md reading plan for each milestone. Follow only the current plan, using explicit Read offset/limit pairs once per range. The initial M1 plan is (29,76), (119,77), (337,26): 12,123 characters covering architecture/map, starts/hooks/phases and DOM/layout. The current acceptance criteria are already in the build prompt. The map is in the first assigned range, so reading this README, maze.txt or the entire specification again is unnecessary.

After the planned reads, implement the milestone. Read relevant existing code in bounded ranges when it exists. Keep individual Write payloads around 200 lines or fewer by using modules, then apply focused edits; implement all required behaviour of the current milestone. This keeps room for code within the unchanged 32k context and 4096-token response limit.

Create index.html, css/style.css and classic JavaScript files under js/. No game implementation is supplied in this seed. Use only the advertised Read, Edit, Write and Glob tools. The external verifier runs the browser and deterministic checks after each attempt; report that you have not run those external tests yourself.

Return the final explanation in chat. Do not create scratch files or a separate report unless the task explicitly requests one. Successful automated checks do not replace the pending human visual/playability review.
