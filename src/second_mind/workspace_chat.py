"""Only direct, authenticated messages enter this interpreter."""

import json
import re

from .automation_rules import RuleError
from .workspace_models import Settings, UpdateGoal

MODES = {
    "реактивный": "reactive",
    "наблюдатель": "observer",
    "советник": "advisor",
    "ограниченный исполнитель": "executor",
}


def choose(items, field, phrase):
    phrase = phrase.strip(' «»"').casefold()
    matches = [r for r in items if phrase in r[field].casefold()]
    exact = [r for r in matches if r[field].casefold() == phrase]
    matches = exact or matches
    if not matches:
        raise RuleError("Подходящих записей нет. Уточните название.")
    if len(matches) > 1:
        raise RuleError("Уточните название · " + " / ".join(r[field] for r in matches[:8]))
    return matches[0]


async def handle(w, text, conversation):
    t = text.strip().rstrip(".!?").strip()
    raw = t.casefold()
    call = w.owner
    if match := re.fullmatch(
        r"(короткие сводки|подробные сводки|включи уведомления о поручениях в telegram|отключи уведомления о поручениях в telegram)",
        raw,
    ):
        settings = (await call("get_background_activity"))["settings"]
        if "telegram" in raw:
            settings["telegram"] = raw.startswith("включи")
        else:
            settings["brief"] = raw.startswith("короткие")
        await w.configure(Settings(**settings))
        return "Настройки сохранены."
    if raw in (
        "отключи фоновую активность",
        "останови фоновую активность",
        "стоп фон",
        "останови фон",
    ):
        await call("stop_background_activity")
        return "Фоновые запуски остановлены. Остановка сохранена."
    if raw in ("покажи фоновую активность", "какой режим автономности", "что выполняется в фоне"):
        st = await call("get_background_activity")
        return (
            (
                "Фон остановлен"
                if st["stopped"]
                else "Режим · " + next(k for k, v in MODES.items() if v == st["settings"]["mode"])
            )
            + " "
            + st["last_error"]
        )
    if match := re.fullmatch(r"(?:включи режим|установи режим автономности) (.+)", raw):
        if match[1] not in MODES:
            return None
        settings = (await call("get_background_activity"))["settings"]
        settings["mode"] = MODES[match[1]]
        st = await w.configure(Settings(**settings))
        return "Режим · " + match[1] + (". Остановка сохранена." if st["stopped"] else "")
    if raw == "возобнови фоновую активность":
        await w.configure(
            Settings(**(await call("get_background_activity"))["settings"]), restart=True
        )
        return "Глобальная остановка снята."
    if match := re.fullmatch(
        r"(включи|отключи) (инициативы|исследования|консолидацию|поручения|цели|планирование|решения|сводки|проекты)",
        raw,
    ):
        feature = dict(
            zip(
                [
                    "инициативы",
                    "исследования",
                    "консолидацию",
                    "поручения",
                    "цели",
                    "планирование",
                    "решения",
                    "сводки",
                    "проекты",
                ],
                [
                    "initiatives",
                    "research",
                    "reflection",
                    "assignments",
                    "goals",
                    "planning",
                    "decisions",
                    "briefing",
                    "projects",
                ],
                strict=True,
            )
        )[match[2]]
        settings = (await call("get_background_activity"))["settings"]
        disabled = set(settings["disabled"])
        (disabled.add if match[1] == "отключи" else disabled.discard)(feature)
        settings["disabled"] = sorted(disabled)
        await w.configure(Settings(**settings))
        return "Настройки сохранены."
    if match := re.fullmatch(
        r"консолидация (вручную|по расписанию|при простое|по порогу)(?: (\d+))?", raw
    ):
        settings = (await call("get_background_activity"))["settings"]
        settings["reflection"] = {
            "вручную": "manual",
            "по расписанию": "scheduled",
            "при простое": "idle",
            "по порогу": "threshold",
        }[match[1]]
        if match[2]:
            settings["threshold" if match[1] == "по порогу" else "minutes"] = int(match[2])
        await w.configure(Settings(**settings))
        return "Расписание сохранено. Фоновая работа зависит от режима автономности."
    if match := re.fullmatch(r"(?:состав сводки|включи в сводку)[ :]+(.+)", raw):
        parts = {
            "цели": "goals",
            "проекты": "projects",
            "исследования": "research",
            "поручения": "assignments",
            "предложения": "initiatives",
            "решения": "decisions",
            "этапы": "milestones",
            "память": "reflection",
        }
        wanted = [v for k, v in parts.items() if k in match[1]]
        if not wanted:
            return "Укажите разделы · " + ", ".join(parts)
        settings = (await call("get_background_activity"))["settings"]
        settings["sections"] = wanted
        await w.configure(Settings(**settings))
        return "Состав сводки обновлён."
    if match := re.fullmatch(
        r"привяжи (задачу|проект|документ|знание|сущность|автоматизацию) (.+?) к цели (.+)", raw
    ):
        item = choose(await call("list_goals"), "title", match[3])
        data = {k: item[k] for k in UpdateGoal.model_fields}
        domain = {
            "задачу": "task",
            "проект": "project_id",
            "документ": "document",
            "знание": "memory",
            "сущность": "entity",
            "автоматизацию": "automation",
        }[match[1]]
        info = await call("get_workspace")
        selected = choose(
            info["projects"] if domain == "project_id" else info["selectors"][domain],
            "name",
            match[2],
        )
        if domain == "project_id":
            data[domain] = selected["id"]
        elif selected["id"] not in data[domain]:
            data[domain].append(selected["id"])
        await call("update_goal", data)
        return "Связано · " + item["title"] + " → " + selected["name"]
    if match := re.fullmatch(
        r"(добавь этап|добавь вопрос|закрой этап|закрой вопрос) (.+?) (?:в проекте|в проект) (.+)",
        t,
        re.I,
    ):
        p = choose((await call("get_workspace"))["projects"], "name", match[3])
        kind = "stage" if "этап" in match[1].casefold() else "question"
        data = dict(project_id=p["id"], title=match[2], kind=kind)
        if match[1].casefold().startswith("закрой"):
            old = await call("get_project_overview", dict(id=p["id"]))
            row = choose(
                [m for m in old["plan"] if not m["done"] and m["kind"] == kind], "title", match[2]
            )
            data.update(id=row["id"], done=True, title=row["title"], due=row["due"])
        await call("save_milestone", data)
        return p["name"] + " · " + data["title"]
    if raw in (
        "покажи мои цели",
        "какие у меня сейчас цели",
        "мои цели",
        "покажи цели",
        "какие у меня цели",
        "/goals",
        "каким должен быть следующий шаг",
        "какой следующий шаг",
    ):
        goals = await call("list_goals")
        return (
            "\n".join(
                f"{r['title']} · {r['status']} · {r['progress']} → {r['next']}"
                for r in goals
                if r["status"] not in ("archived", "cancelled")
            )
            or "Целей пока нет."
        )
    if match := re.fullmatch(
        r"(создай цель|добавь цель|моя цель|поставь цель|хочу когда-нибудь|хотелось бы|возможно, я хочу|думаю о цели)[\s:—-]+(.+)",
        t,
        re.I,
    ):
        status = (
            "active"
            if match[1].casefold() in ("создай цель", "добавь цель", "моя цель", "поставь цель")
            else "proposed"
        )
        item = await call("create_goal", dict(title=match[2], original=t, status=status))
        return (
            "Цель добавлена · "
            if status == "active"
            else "Предложение цели. Для активации напишите «Подтверди цель …» · "
        ) + item["title"]
    if match := re.fullmatch(r"(подтверди|приостанови|заверши|отмени|архивируй) цель (.+)", raw):
        item = choose(await call("list_goals"), "title", match[2])
        data = {k: item[k] for k in UpdateGoal.model_fields}
        data["status"] = {
            "подтверди": "active",
            "приостанови": "paused",
            "заверши": "achieved",
            "отмени": "cancelled",
            "архивируй": "archived",
        }[match[1]]
        await call("update_goal", data)
        return item["title"] + " · " + data["status"]
    if match := re.fullmatch(
        r"(?:составь план|покажи прогресс|следующий шаг) (?:для цели|цели|по цели) (.+)", raw
    ):
        item = choose(await call("list_goals"), "title", match[1])
        return "\n".join(
            [
                item["title"] + " · " + item["progress"],
                "Следующий шаг · " + item["next"],
                *[
                    f"{i + 1}. {job['title']}"
                    for i, job in enumerate(item["tasks"])
                    if job["status"] in ("open", "in_progress")
                ],
            ]
        )
    if raw in (
        "покажи свои предложения",
        "покажи предложения",
        "покажи инициативы",
        "какие вопросы требуют моего внимания",
        "найди инициативы",
    ):
        items = await call("scan_initiatives" if raw == "найди инициативы" else "list_initiatives")
        answer = "\n".join(r["reason"] + " → " + r["action"] for r in items)
        if "вопросы" in raw:
            answer += "\n" + await call("get_personal_briefing")
        return answer.strip() or "Нет новых предложений."
    if match := re.fullmatch(
        r"(прими|отклони|отложи|больше не предлагай) (?:предложение|инициативу)(?: (.+))?", raw
    ):
        item = choose(await call("list_initiatives"), "reason", match[2] or "")
        await call(
            "initiative_feedback",
            dict(
                id=item["id"],
                action={
                    "прими": "accepted",
                    "отклони": "dismissed",
                    "отложи": "postponed",
                    "больше не предлагай": "muted",
                }[match[1]],
            ),
        )
        return "Реакция сохранена. Действия по предложению не запускались."
    if raw in (
        "что нового ты узнал за последнее время",
        "покажи сводки памяти",
        "запусти консолидацию памяти",
        "осмысли знания",
    ):
        if raw.startswith(("запусти", "осмысли")):
            await call("run_memory_consolidation")
        return (
            "\n".join(
                s["body"]
                + "\nИсточники · "
                + ", ".join(
                    f"{r['updated_at'][:10]} (версия {r['version']})"
                    for r in json.loads(s["sources"])
                )
                for s in (await call("get_consolidation_results"))[:3]
            )
            or "Сводок пока нет."
        )
    if raw in ("персональная сводка", "дай персональную сводку", "покажи персональную сводку"):
        return await call("get_personal_briefing") or "Нет актуальных записей."
    if match := re.fullmatch(
        r"(?:что мне осталось сделать по этому проекту|на каком этапе сейчас мой проект|что мы уже решили|что осталось сделать|покажи проект|открытые вопросы проекта|покажи план проекта|что осталось по проекту)(?: (.+))?",
        raw,
    ):
        target = choose((await call("get_workspace"))["projects"], "name", match[1] or "")
        p = await call("get_project_overview", dict(id=target["id"]))
        return "\n".join(
            [
                p["name"] + " · " + p["stage"],
                *p["next"],
                *p["questions"],
                *[d["question"] + " → " + d["choice"] for d in p["decisions"] if d["choice"]],
            ]
        )
    if match := re.fullmatch(
        r"(подготовь исследование|создай поручение|начни исследование|поручи в фоне|исследуй в фоне)[\s:—-]+(.+)",
        t,
        re.I,
    ):
        request = match[2]
        if request.casefold() in ("по этому вопросу", "по этой теме"):
            prev = await w.db.fetch_one(
                """SELECT content FROM messages WHERE conversation_id=? AND role='user'
                AND created_at>(SELECT history_after FROM profile_settings) AND coalesce(json_extract(metadata_json,'$.untrusted'),0)=0 AND coalesce(json_extract(metadata_json,'$.private'),0)=0
                ORDER BY rowid DESC LIMIT 1 OFFSET 1""",
                (conversation,),
            )
            if not prev:
                return "Уточните вопрос исследования."
            request = prev["content"]
        question, *filters = request.split("|")
        job_data = dict(request=question.strip(), background="в фоне" in match[1].casefold())
        if filters:
            info = await call("get_workspace")
            sources = []
            for field in filters:
                label, _, name = field.strip().partition(" ")
                if label.casefold() in ("документы", "память"):
                    sources.append("documents" if label.casefold() == "документы" else "memory")
                elif label.casefold() in ("проект", "цель"):
                    project = label.casefold() == "проект"
                    match_item = choose(
                        info["projects"] if project else info["goals"],
                        "name" if project else "title",
                        name,
                    )
                    job_data["project_id" if project else "goal_id"] = match_item["id"]
                    sources.append("project" if project else "goal")
                elif label.casefold() in ("источник", "документ") and name:
                    provider = label.casefold() == "источник"
                    selected = choose(
                        info["selectors"]["providers" if provider else "document"], "name", name
                    )
                    job_data.setdefault("providers" if provider else "documents", []).append(
                        selected["id"]
                    )
                    if not provider and "documents" not in sources:
                        sources.append("documents")
                else:
                    return "Уточните источник · документы, память, проект, цель или источник по названию."
            job_data["sources"] = sources
        job = await call(
            "create_research" if "исслед" in match[1].casefold() else "start_assignment", job_data
        )
        return (
            request
            + "\n"
            + "\n".join(s["spec"]["label"] for s in job["steps"])
            + (
                "\nРазрешён фоновый запуск."
                if job["background"]
                else "\nДля следующего шага напишите «Продолжи поручение»."
            )
        )
    if match := re.fullmatch(r"(пропусти шаг|повтори шаг|подтверждаю повтор шага)(?: (.+))?", raw):
        j = choose(
            [j for j in await call("list_assignments") if j["status"] == "review"],
            "request",
            match[2] or "",
        )
        await call(
            "review_step",
            dict(
                id=j["id"],
                action={
                    "пропусти шаг": "skip",
                    "повтори шаг": "retry",
                    "подтверждаю повтор шага": "approve",
                }[match[1]],
            ),
        )
        return "Поручение готово к продолжению."
    if raw in ("покажи поручения", "покажи исследования"):
        return (
            "\n".join(
                f"{j['request']} · {j['done']}/{j['total']} · {j['status']}"
                for j in await call("list_assignments")
                if "исслед" not in raw or j["kind"] == "research"
            )
            or "Нет поручений."
        )
    if match := re.fullmatch(
        r"(останови|приостанови|отмени|продолжи|покажи результат|покажи статус) (?:это )?(исследование|исследования|поручение|поручения|работу над проектом)(?: (.+))?",
        raw,
    ):
        jobs = await call("list_assignments")
        if "исслед" in match[2]:
            jobs = [j for j in jobs if j["kind"] == "research"]
        if not match[1].startswith("покажи"):
            jobs = [j for j in jobs if j["status"] not in ("completed", "cancelled")]
        if match[2] == "работу над проектом":
            target = choose((await call("get_workspace"))["projects"], "name", match[3] or "")
            jobs = [j for j in jobs if j["project_id"] == target["id"]]
            job = choose(jobs, "request", "")
        else:
            job = choose(jobs, "request", match[3] or "")
        op = {
            "останови": "pause",
            "приостанови": "pause",
            "отмени": "cancel",
            "продолжи": "resume" if job["status"] == "paused" else "advance",
        }.get(match[1])
        result = await call(
            op + "_assignment" if op else "get_assignment_results", dict(id=job["id"])
        )
        return result["result"] or "\n".join(
            [
                result["request"],
                *[
                    s["spec"]["label"] + " · " + (s["error"] or s["status"])
                    for s in result["steps"]
                ],
            ]
        )
    if match := re.fullmatch(r"(сравни варианты|запиши решение) (.+?)\s*\|\s*(.+)", t, re.I):
        parts = [p.strip() for p in match[3].split("|")]
        record = match[1].casefold().startswith("запиши")
        choice, rationale = parts[-2:] if record and len(parts) >= 4 else ("", "")
        options = [dict(name=p) for p in (parts[:-2] if choice else parts)]
        d = await call(
            "record_decision" if record else "compare_alternatives",
            dict(question=match[2], options=options, choice=choice, rationale=rationale),
        )
        return (
            d["question"]
            + "\n"
            + "\n".join(o["name"] for o in d["options"])
            + ("\nВыбор · " + choice if choice else "\nНет оценок по критериям.")
        )
    if raw in ("покажи решения", "история решений"):
        return (
            "\n".join(
                d["question"] + " → " + (d["choice"] or "ожидает решения")
                for d in await call("get_decision_history")
            )
            or "Решений нет."
        )
    return None
