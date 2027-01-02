"""A skill is a category. Only the catalogue resolves categories into schemas."""
import re

from sessions.tool_catalog import filter_local_payload, local_tool_names, _registered_tool_description
from skill_manager import skill_manager
from skills_catalog_builder import build_tool_definitions
from web_tools_state import unavailable_web_tools


def permitted_payload(payload):
    skills = [s for s in payload["skills"] if s["skill_name"] != "Tool Selection"]
    local = {**payload, "skills": skills}
    return filter_local_payload(local, local_tool_names(local))


class Catalogue:
    threshold = 0.5

    def __init__(self, payload, web_enabled, *, registered_skills=None):
        self.payload = permitted_payload(payload)
        self.groups = {}
        self.descriptions = {}
        self.questions = {}
        self.names = set()
        self.selected = []
        hidden = unavailable_web_tools(web_enabled)
        schemas = {d["function"]["name"]: d for d in build_tool_definitions(self.payload)}
        for skill in self.payload["skills"]:
            names = local_tool_names({"skills": [skill]}) - hidden
            definitions = [schemas[name] for name in sorted(names)]
            self.add(skill["skill_name"], skill["purpose"], definitions)
        # The lab supplies a frozen snapshot from the running agent.
        if registered_skills is None:
            registered_skills = skill_manager.list_skills()
        # A gateway can host a specialist's operations without becoming another
        # decision question. Only registered categories supply selection criteria.
        registered = {}
        for skill in registered_skills:
            for tool in skill["tools"]:
                if tool["transport"] == "http" and tool["name"] not in hidden:
                    registered.setdefault(tool.get("category") or skill["name"], []).append(tool)
        for skill in registered_skills:
            if skill["name"] in {"Tool Selection", "koredatagateway"}:
                continue
            definitions = [
                dict(type="function", function=dict(name=t["name"], description=_registered_tool_description(t),
                                                     parameters=t["parameters"]))
                for t in registered.get(skill["name"], [])
            ]
            self.add(skill["name"], skill["selection_description"], definitions)

    def add(self, skill, description, definitions):
        if not definitions:
            return
        key = re.sub(r"[^a-z0-9]+", "_", skill.lower()).strip("_")
        if not key or key == "result_pages" or key in self.groups:
            raise ValueError(f"Invalid or ambiguous skill category: {skill}")
        names = {d["function"]["name"] for d in definitions}
        if names & (self.names | {"open_tools", "read_result"}):
            raise ValueError(f"Conflicting tool names in {skill}")
        self.names.update(names)
        self.groups[key] = definitions
        self.descriptions[key] = description[:400]
        self.questions[key] = dict(type="noul", instructions=(
            f"Should the assistant use this capability for the user's request? {description[:400]} "
            "Consider implicit needs as well as explicit requests. Exclude completed steps, "
            "quoted examples and prohibited actions."
        ))

    def select(self, answers):
        if set(answers) != self.questions.keys():
            raise ValueError(f"Unexpected or missing categories: {sorted(set(answers) ^ self.questions.keys())}")
        scores = {}
        for key in self.questions:
            answer = answers[key]
            score = answer.get("noul") if isinstance(answer, dict) else None
            if type(score) not in (float, int) or not 0 <= score <= 1:
                raise ValueError(f"Invalid decision probability for {key}")
            scores[key] = score
        self.selected = [key for key, score in scores.items() if score >= self.threshold]
        return scores

    def definitions(self, blocked):
        return [d for key in self.selected for d in self.groups[key] if d["function"]["name"] not in blocked]
