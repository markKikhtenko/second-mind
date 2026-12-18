"""Closed input schemas shared by the registry, Desktop API and MCP."""

import re
from typing import Annotated, Literal

from pydantic import Field, StringConstraints, model_validator

from .automation_rules import Strict
from .research import SENSITIVE

Text = Annotated[str, StringConstraints(min_length=1, max_length=500)]
Note = Annotated[str, StringConstraints(max_length=1600)]
Key = Annotated[str, StringConstraints(pattern=r"^[\w.-]{1,100}$")]
Day = Annotated[str, StringConstraints(pattern=r"^\d{4}-\d\d-\d\d$")]
Refs = Annotated[list[Key], Field(max_length=64)]
Feature = Literal[
    "goals",
    "projects",
    "planning",
    "assignments",
    "initiatives",
    "reflection",
    "research",
    "decisions",
    "briefing",
]
Section = Literal[
    "goals",
    "projects",
    "assignments",
    "initiatives",
    "reflection",
    "research",
    "decisions",
    "milestones",
]
SECRET = re.compile(
    r"(?i)парол[ья]|секретн\w* ключ|токен|-----BEGIN |://[^/\s]+@|[?&](?:key|sig|auth|code)=|\d{7,}:[\w-]{25,}|\b[A-Za-z0-9_+/=-]{48,}\b"
)


class Input(Strict):
    @model_validator(mode="after")
    def safe(self):
        from datetime import date

        raw = self.model_dump_json()
        if len(raw) > 24000 or SECRET.search(raw) or SENSITIVE.search(raw):
            raise ValueError("Уберите секреты или сократите запрос")
        if getattr(self, "due", None):
            date.fromisoformat(self.due)
        return self


class ById(Input):
    id: Key


class Search(Input):
    query: Note = ""


class Goal(Input):
    title: Text
    description: Note = ""
    category: Text = "Личное"
    priority: int = Field(1, ge=0, le=5, strict=True)
    status: Literal[
        "proposed",
        "active",
        "scheduled",
        "paused",
        "attention",
        "achieved",
        "cancelled",
        "archived",
    ] = "proposed"
    outcome: Note = ""
    criteria: Note = ""
    due: Day | None = None
    project_id: Key | None = None
    task: Refs = []
    entity: Refs = []
    document: Refs = []
    memory: Refs = []
    dependency: Refs = []
    automation: Refs = []
    constraints: Note = ""
    estimate: int | None = Field(None, ge=0, le=100, strict=True)
    next_action: Note = ""


class CreateGoal(Goal):
    original: Note = ""


class UpdateGoal(Goal, ById):
    pass


class Milestone(Input):
    id: Key | None = None
    project_id: Key
    title: Text
    kind: Literal["stage", "milestone", "question", "risk", "constraint"] = "milestone"
    done: bool = False
    due: Day | None = None


class Plan(Input):
    request: Text
    goal_id: Key | None = None
    project_id: Key | None = None
    sources: list[Literal["memory", "documents", "goal", "project"]] = Field(
        default=[], max_length=4
    )
    documents: Refs = []
    providers: list[Key] = Field(default=[], max_length=4)
    inputs: Note = ""
    criteria: Note = ""
    background: bool = Field(False, strict=True)
    max_seconds: int = Field(60, ge=1, le=180)
    max_operations: int = Field(8, ge=1, le=10)
    max_external: int = Field(2, ge=0, le=4)
    context_chars: int = Field(8000, ge=1000, le=24000)

    @model_validator(mode="after")
    def bounds(self):
        if len(set(self.sources)) != len(self.sources) or len(set(self.providers)) != len(
            self.providers
        ):
            raise ValueError("Повтор источника")
        if (
            len(self.providers) > self.max_external
            or len(self.sources) + len(self.providers) + 1 > self.max_operations
        ):
            raise ValueError("Превышен бюджет плана")
        if (
            ("goal" in self.sources and not self.goal_id)
            or ("project" in self.sources and not self.project_id)
            or (self.documents and "documents" not in self.sources)
        ):
            raise ValueError("Не задан источник")
        return self


class Revise(Plan, ById):
    pass


class Review(ById):
    action: Literal["skip", "retry", "approve"]


class Feedback(ById):
    action: Literal["accepted", "dismissed", "postponed", "edit", "muted"]
    replacement: Note = ""
    days: int = Field(1, ge=1, le=90)


class Alternative(Input):
    name: Text
    pros: Note = ""
    cons: Note = ""
    risks: Note = ""
    unknown: Note = ""
    sources: Note = ""
    scores: dict[Text, Annotated[float, Field(ge=0, le=10)]] = Field(default={}, max_length=12)


class Decision(Input):
    question: Text
    project_id: Key | None = None
    context: Note = ""
    constraints: Note = ""
    requirements: Note = ""
    criteria: Note = ""
    sources: Note = ""
    options: list[Alternative] = Field(min_length=2, max_length=10)
    weights: dict[Text, Annotated[float, Field(gt=0, le=100)]] = Field(default={}, max_length=12)
    choice: Note = ""
    rationale: Note = ""
    previous: Key | None = None

    @model_validator(mode="after")
    def consistent(self):
        names = {o.name for o in self.options}
        if (
            len(names) != len(self.options)
            or self.choice
            and (self.choice not in names or not self.rationale)
        ):
            raise ValueError("Проверьте варианты и обоснование выбора")
        if self.weights and any(o.scores.keys() != self.weights.keys() for o in self.options):
            raise ValueError("Для каждого веса нужна оценка от 0 до 10 у всех вариантов")
        return self


class Settings(Input):
    mode: Literal["reactive", "observer", "advisor", "executor"] = "reactive"
    disabled: list[Feature] = Field(default=[], max_length=9)
    reflection: Literal["manual", "scheduled", "idle", "threshold"] = "manual"
    minutes: int = Field(60, ge=5, le=1440)
    threshold: int = Field(10, ge=1, le=100)
    batch: int = Field(32, ge=2, le=100)
    seconds: int = Field(15, ge=1, le=60)
    sections: list[Section] = Field(default=[], max_length=8)
    telegram: bool = Field(False, strict=True)
    brief: bool = True


class Remove(ById):
    table: Literal[
        "goals",
        "assignments",
        "project_milestones",
        "initiatives",
        "derived_summaries",
        "decisions",
    ]


class Correction(ById):
    body: str = Field(min_length=1, max_length=6000)


READ = {
    "list_goals": Search,
    "search_goals": Search,
    "get_goal_progress": ById,
    "get_project_overview": ById,
    "get_project_next_actions": ById,
    "create_execution_plan": Plan,
    "get_assignment_status": ById,
    "get_assignment_results": ById,
    "list_assignments": Search,
    "list_initiatives": Input,
    "get_consolidation_results": Input,
    "get_research_results": ById,
    "compare_alternatives": Decision,
    "get_decision_history": Search,
    "get_personal_briefing": Input,
    "get_background_activity": Input,
    "get_workspace": Input,
}
WRITE = {
    "create_goal": CreateGoal,
    "update_goal": UpdateGoal,
    "save_milestone": Milestone,
    "start_assignment": Plan,
    "pause_assignment": ById,
    "resume_assignment": ById,
    "cancel_assignment": ById,
    "advance_assignment": ById,
    "revise_assignment": Revise,
    "review_step": Review,
    "scan_initiatives": Input,
    "initiative_feedback": Feedback,
    "accept_initiative": ById,
    "dismiss_initiative": ById,
    "postpone_initiative": ById,
    "run_memory_consolidation": Input,
    "create_research": Plan,
    "recheck_research": ById,
    "record_decision": Decision,
    "correct_summary": Correction,
    "remove_workspace_item": Remove,
    "stop_background_activity": Input,
}
SKILLS = [
    "goal-management",
    "goal-decomposition",
    "personal-project-management",
    "milestone-tracking",
    "next-action-planning",
    "initiative-generation",
    "initiative-validation",
    "memory-reflection",
    "research-planning",
    "evidence-synthesis",
    "decision-support",
    "alternative-comparison",
    "long-running-assignment",
    "progress-reporting",
    "autonomy-boundaries",
]
