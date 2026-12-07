"""A dependency-free interview with optional drafts outside the project."""
import json
from pathlib import Path

from .inception_state import write_json, writer_lock


QUESTIONS = (
    ("users", "Who will use it?", "Not decided"),
    ("scope", "What must the first version do?", "Not decided"),
    ("excluded", "What should wait until later?", "Not decided"),
    ("stack", "Preferred technologies (or help me choose)?", "Help me choose"),
    ("constraints", "Budget, deadline, hosting or other constraints?", "Not decided"),
    ("success", "How will you know the first version succeeds?", "Not decided"),
)
ADAPTERS = ("codex", "claude", "copilot", "opencode", "all")
FIELDS = ("path", "name", "idea", *(key for key, _, _ in QUESTIONS), "adapter")
QUESTION_PROMPTS = {key: (label, default) for key, label, default in QUESTIONS}


class Draft:
    def __init__(self, path):
        if not path.strip():
            raise ValueError("Provide a file path for the intake draft.")
        requested = Path(path).expanduser()
        self.path = requested.parent.resolve() / requested.name
        if not self.path.parent.is_dir():
            raise ValueError("The intake draft needs an existing parent directory.")
        self.snapshot = self.read()

    def read(self):
        if self.path.is_symlink():
            raise ValueError("Choose an intake draft file that is not a symbolic link.")
        try:
            return self.path.read_bytes()
        except FileNotFoundError:
            return None

    def answers(self):
        if self.snapshot is None:
            return {}
        document = json.loads(self.snapshot)
        if (not isinstance(document, dict) or document.get("kind") != "uasef-intake"
                or type(document.get("schema_version")) is not int or document["schema_version"] != 1):
            raise ValueError("Unsupported intake draft format.")
        answers = document.get("answers")
        if (not isinstance(answers, dict) or any(key not in FIELDS or not isinstance(value, str) or not value.strip()
                                                for key, value in answers.items())
                or ("path" in answers and not Path(answers["path"]).is_absolute())
                or ("adapter" in answers and answers["adapter"] not in ADAPTERS)):
            raise ValueError("Invalid answers in the intake draft.")
        return answers

    def save(self, answers):
        lock_name = f".{self.path.name}.lock"
        if self.path.with_name(lock_name).is_symlink():
            raise ValueError("The intake draft lock must be a regular file.")
        with writer_lock(self.path, lock_name=lock_name, description="the intake draft"):
            self.check_current()
            write_json(self.path, {"kind": "uasef-intake", "schema_version": 1, "answers": answers})
            self.snapshot = self.read()

    def check_current(self):
        if self.read() != self.snapshot:
            raise ValueError("The intake draft changed in another session. Resume from the saved draft.")


def target_path(value, existing, draft):
    target = Path(value).expanduser().resolve()
    if draft and draft.path.is_relative_to(target):
        raise ValueError("Keep the intake draft outside the project folder.")
    if (target / ".uasef" / "state.json").exists():
        raise ValueError("Project already initialized; choose a new folder.")
    if target.exists() and (not target.is_dir() or (any(target.iterdir()) and not existing)):
        raise ValueError("Target is not an empty folder. Use --existing to add UASEF to an existing project.")
    return target


def ask(label, default="", choices=()):
    while True:
        value = input(f"  {label}" + (f" [{default}]" if default else "") + ": ").strip() or default
        if value and (not choices or value in choices):
            return value
        print("  Choose: " + ", ".join(choices) if choices else "  Please enter an answer.")


def ask_field(field, answers, args, draft):
    if field == "path":
        value = ask("Project folder", answers.get(field, args.path))
        answers[field] = str(target_path(value, args.existing, draft))
    elif field == "adapter":
        answers[field] = ask("Coding assistant: " + ", ".join(ADAPTERS), answers.get(field, args.adapter), ADAPTERS)
    else:
        if field == "name":
            label, default = "Project name", args.name or Path(answers["path"]).name
        elif field == "idea":
            label, default = "What do you want to build, and what problem does it solve?", args.idea or ""
        else:
            label, default = QUESTION_PROMPTS[field]
        answers[field] = ask(label, answers.get(field, default))
    if draft:
        draft.save(answers)


def collect(args):
    print("\nUASEF / Guided project setup\nAnswer in plain language. Enter keeps the default; Ctrl+C cancels.\nDo not enter passwords, tokens, or other secrets.\n")
    draft = Draft(args.draft) if getattr(args, "draft", None) is not None else None
    answers = draft.answers() if draft else {}
    if "path" in answers:
        target_path(answers["path"], args.existing, draft)
    try:
        for field in FIELDS:
            if field not in answers:
                ask_field(field, answers, args, draft)
        while True:
            print("\nReview project setup")
            for field in FIELDS:
                print(f"  {field.title()}: {answers[field]}")
            print("\nThis creates UASEF planning files and instructions. It does not build the app or approve architecture.")
            choice = ask("Create project, edit all answers, edit one answer, or cancel?", "cancel",
                         ("create", "edit", "edit-answer", "cancel"))
            if choice == "cancel":
                break
            if choice == "edit-answer":
                field = ask("Answer to edit (" + ", ".join(FIELDS) + ")", choices=FIELDS)
                ask_field(field, answers, args, draft)
                continue
            if choice == "edit":
                for field in FIELDS:
                    ask_field(field, answers, args, draft)
                continue
            if draft:
                draft.check_current()
            args.path = str(target_path(answers["path"], args.existing, draft))
            args.name = answers["name"]
            args.adapter = answers["adapter"]
            args.idea = answers["idea"] + "\n\n## Guided intake (user declarations; pending validation)\n\n" + "\n\n".join(f"### {label}\n\n{answers[key]}" for key, label, _ in QUESTIONS)
            return True
    except (KeyboardInterrupt, EOFError):
        print()
    print("Cancelled. No project files created.")
    if draft and draft.snapshot is not None:
        print(f"Answers saved in {draft.path}. Run again with the same --draft file to resume.")
    return False
