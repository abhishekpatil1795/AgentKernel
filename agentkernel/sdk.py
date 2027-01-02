"""Minimal typed synchronous client; no credentials written to disk."""

from __future__ import annotations

import httpx

from .contracts import Agent, RunRequest, Workflow


class Client:
    def __init__(self, url: str = "http://127.0.0.1:8000", token: str | None = None):
        self.http = httpx.Client(
            base_url=url.rstrip("/") + "/api/v1",
            timeout=15,
            trust_env=False,
            headers={"Authorization": "Bearer " + token} if token else {},
        )

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.http.close()

    def request(self, method: str, path: str, **kwargs):
        response = self.http.request(method, path, **kwargs)
        response.raise_for_status()
        return response.json()

    def login(self, organization: str, username: str, password: str, register: bool = False):
        data = self.request(
            "POST",
            "/auth/" + ("register" if register else "login"),
            json={
                "organization": organization,
                "username": username,
                "password": password,
            },
        )
        self.http.headers["Authorization"] = "Bearer " + data["token"]
        return {k: v for k, v in data.items() if k != "token"}

    def logout(self):
        result = self.request("POST", "/auth/logout", json={})
        self.http.headers.pop("Authorization", None)
        return result

    def create_agent(self, agent: Agent):
        return self.request("POST", "/agents", json=agent.model_dump())

    def create_workflow(self, workflow: Workflow):
        return self.request("POST", "/workflows", json=workflow.model_dump())

    def submit(self, workflow_id: str, request: RunRequest, idempotency_key: str):
        return self.request(
            "POST",
            f"/workflows/{workflow_id}/runs",
            json=request.model_dump(),
            headers={"Idempotency-Key": idempotency_key},
        )

    def run(self, run_id: str):
        return self.request("GET", f"/runs/{run_id}")
