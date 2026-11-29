"""The agents (PRD §6). Each one builds a narrow context from the ledger, calls the
model with a constrained output or a small tool set, and writes its result through the
operations layer. None of them import LangGraph: orchestration lives elsewhere."""
