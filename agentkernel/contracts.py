"""Typed, bounded request contracts; tools never accept executable code or URLs."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Credentials(Strict):
    organization: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9 _.-]*$")
    username: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.@-]*$")
    password: str = Field(min_length=10, max_length=128)


class Member(Strict):
    username: str = Field(min_length=2, max_length=80, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.@-]*$")


class AcceptInvitation(Strict):
    invitation: str = Field(min_length=32, max_length=128)
    password: str = Field(min_length=10, max_length=128)


Capability = Literal["model.generate", "document.inspect", "finance.record"]
Provider = Literal["mock-primary", "mock-backup", "openai", "anthropic", "ollama"]
Effect = Literal["allow", "deny", "approval"]


class Agent(Strict):
    name: str = Field(min_length=1, max_length=100)
    capabilities: list[Capability] = Field(max_length=3)
    providers: list[Provider] = Field(min_length=1, max_length=2)

    @model_validator(mode="after")
    def unique(self):
        if len(set(self.capabilities)) != len(self.capabilities) or len(set(self.providers)) != len(
            self.providers
        ):
            raise ValueError("Duplicate capability or provider")
        return self


class ModelArgs(Strict):
    prompt: str = Field(min_length=1, max_length=4000)
    simulate_failure: bool = False


class DocumentArgs(Strict):
    text: str = Field(min_length=1, max_length=4000)


class FinanceArgs(Strict):
    reference: str = Field(min_length=1, max_length=100, pattern=r"^[A-Za-z0-9_.-]+$")
    amount: int = Field(strict=True, gt=0, le=1000000)


ARG_TYPES: dict[str, type[Strict]] = {
    "model.generate": ModelArgs,
    "document.inspect": DocumentArgs,
    "finance.record": FinanceArgs,
}
COST = {"model.generate": 3, "document.inspect": 1, "finance.record": 1}


class Node(Strict):
    key: str = Field(min_length=1, max_length=50, pattern=r"^[a-zA-Z0-9_-]+$")
    capability: Capability
    args: dict
    depends_on: list[str] = Field(default_factory=list, max_length=30)

    @model_validator(mode="after")
    def bind(self):
        self.args = ARG_TYPES[self.capability].model_validate(self.args).model_dump()
        if len(self.depends_on) != len(set(self.depends_on)):
            raise ValueError("Duplicate dependencies")
        return self


class Workflow(Strict):
    name: str = Field(min_length=1, max_length=100)
    agent_id: str = Field(min_length=1, max_length=64)
    nodes: list[Node] = Field(min_length=1, max_length=30)

    @model_validator(mode="after")
    def dag(self):
        pending = {n.key: set(n.depends_on) for n in self.nodes}
        if len(pending) != len(self.nodes):
            raise ValueError("Duplicate step key")
        if any(not v <= pending.keys() for v in pending.values()):
            raise ValueError("Unknown dependency")
        while pending:
            ready = {k for k, v in pending.items() if not v}
            if not ready:
                raise ValueError("DAG contains cycle")
            pending = {k: v - ready for k, v in pending.items() if k not in ready}
        return self


class RunRequest(Strict):
    budget: int = Field(strict=True, ge=0, le=1000000, default=100)
    priority: int = Field(strict=True, ge=0, le=10, default=0)


class Policy(Strict):
    effect: Effect


class Budget(Strict):
    limit: int = Field(strict=True, ge=0, le=10000000)
