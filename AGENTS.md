# AgentKernel engineering instructions

Preserve tenant isolation, exact action approval, immutable definitions, durable lease fencing and accounting invariants. Tests must use temporary DBs. Never bind the development API publicly or add a tool that performs arbitrary code or real external effects without authorization and reviewed isolation/reconciliation design. Make claims only from actual evidence. Run regression tests and the demo after changes to critical execution paths.
