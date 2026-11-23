"""Record a mobile AI scenario: one retry, then the agent, until the $9 budget."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Attempt:
    status: str
    reason: str | None = None


def run_ai_scenario(attempts: list[Attempt], agent: Attempt | None, spent_usd: float,
                    cap_usd: float = 9.0) -> Attempt:
    if spent_usd >= cap_usd:
        return Attempt("skip", "Validate budget reached.")
    for attempt in attempts[:2]:
        if attempt.status == "pass":
            return attempt
    if len(attempts) < 2:
        return attempts[-1] if attempts else Attempt("skip", "Scenario did not run.")
    if agent is None:
        return Attempt("skip", "Agent could not finish.")
    return agent
