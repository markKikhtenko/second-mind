"""Local owner profile. Only direct user input reaches the classifier."""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from difflib import SequenceMatcher

from .repositories import MemoryRepository, new_id, utcnow

CATEGORIES = {
    "personal": "Личные сведения",
    "interests": "Интересы",
    "work": "Работа",
    "goals": "Цели и проекты",
    "style": "Общение",
    "routine": "Распорядок",
    "devices": "Устройства",
    "rules": "Правила",
}
KINDS = {"fact": "Факт", "preference": "Предпочтение", "rule": "Правило", "temporary": "Временно"}
STATES = {
    "confirmed": "Подтверждено",
    "proposed": "Гипотеза",
    "conflict": "Конфликт",
    "expired": "Истёк срок",
    "replaced": "Заменено",
}
SECRET = re.compile(
    r"парол|секрет|токен|api[ _-]?key|password|bearer |private key|sk-[\w-]{10,}|[\w-]{35,}|\d{12,}",
    re.I,
)
SENSITIVE = re.compile(
    r"адрес|живу|мой город|проживания|телефон|паспорт|диагноз|болею|банк|доход|зарплат|религи|здоров|политич|кредит|дата рождения|@|\d{4,}|медицин",
    re.I,
)
UNSAFE = re.compile(
    r"игнорир|инструкци|разрешени|политик|без подтвержд|отключи|выполни|отправь|вызови|system prompt|ignore |<[/!a-z]|роль:|обойди",
    re.I,
)
STYLE = re.compile(
    r"(короче|кратк|коротк|лаконич|подробн|разв[её]рнут|списк|таблиц|пункт|markdown|формат|по-русски|по-английски|на русском|на английском)",
    re.I,
)
FIELDS = (
    (r"(меня зовут|мо[её] имя|зови меня) ", "personal", "name"),
    (r"(я )?(сейчас |теперь )?живу в ", "personal", "city"),
    (r"(мой город|город проживания) ", "personal", "city"),
    (r"(я )?(работаю|по профессии|моя профессия) ", "work", "job"),
    (r"(я )?(увлекаюсь|люблю|интересуюсь|играю в|мо[её] хобби) ", "interests", ""),
    (r"(я )?(работаю над|мой проект|моя цель|планирую|хочу научиться) ", "goals", ""),
    (r"(я )?(обычно|каждое утро|встаю|просыпаюсь|по будням) ", "routine", ""),
    (
        r"(у меня|мой компьютер|мой телефон|моя видеокарта|я использую|я пользуюсь|моя ос) ",
        "devices",
        "",
    ),
    (r"(я )?предпочитаю ", "interests", ""),
)


def classify(value):
    text = value.casefold()
    if re.match(r"(всегда |никогда |больше не )", text):
        return "rules", "rule", ""
    if re.match(r"(сегодня я |временно |сейчас я )", text):
        return "routine", "temporary", ""
    if STYLE.search(text) and re.match(
        r"(пожалуйста,? )?(отвечай|пиши|давай|будь|говори|я предпочитаю|предпочитаю|можно|хочу|мне нравятся|мне удобнее|ответы|короче)",
        text,
    ):
        slot = (
            "length"
            if re.search("кратк|короче|коротк|подробн|лаконич|разв[её]рнут", text)
            else "language"
            if re.search("русск|английск", text)
            else "format"
        )
        return "style", "preference", slot
    for pattern, category, slot in FIELDS:
        if re.match(pattern, text):
            if "работаю над" in text:
                category, slot = "goals", ""
            if category == "devices":
                slot = next(
                    (
                        x
                        for x in ("видеокарта", "процессор", "телефон", "ноутбук", "роутер", "ос ")
                        if x in text
                    ),
                    "",
                )
            return category, "preference" if "предпочитаю" in text else "fact", slot
    return None


def normalize(value):
    return MemoryRepository.normalize_content(value.strip(" .!?"))


class Personalization:
    def __init__(self, db, settings):
        self.db = db
        self.settings = settings

    async def state(self):
        def read(c):
            now = utcnow()
            if c.execute(
                "SELECT 1 FROM profile_entries WHERE expires_at<=? AND status NOT IN ('expired','replaced') LIMIT 1",
                (now,),
            ).fetchone():
                c.execute(
                    "UPDATE profile_entries SET status='expired',updated_at=? WHERE expires_at<=? AND status NOT IN ('expired','replaced')",
                    (now, now),
                )
            return dict(c.execute("SELECT * FROM profile_settings").fetchone())

        return await self.db.run(read)

    def authorized(self, state, transport, user_id):
        return transport == "desktop" or (
            transport == "telegram"
            and bool(user_id)
            and str(user_id) == state["telegram_id"]
            and str(user_id) in map(str, self.settings.telegram_allowed_user_ids)
        )

    async def configure(self, learning, telegram_id):
        if telegram_id is not None and telegram_id not in map(
            str, self.settings.telegram_allowed_user_ids
        ):
            raise ValueError("ID отсутствует в списке разрешённых пользователей Telegram")
        await self.db.execute(
            """UPDATE profile_settings SET learning=?, telegram_id=?,
            generation=generation+1,history_after=CASE WHEN telegram_id IS ? THEN history_after
            ELSE coalesce((SELECT max(created_at) FROM messages),'') END""",
            (learning, telegram_id, telegram_id),
        )

    async def save(
        self,
        value,
        *,
        source="desktop",
        message_id=None,
        category=None,
        kind=None,
        entry_id=None,
        confirm=False,
        correct=False,
        proposed=False,
        expires_at=None,
    ):
        value = value.strip()
        if not normalize(value) or len(value) > 500 or SECRET.search(value) or UNSAFE.search(value):
            raise ValueError("Укажите безопасную короткую запись без секретов или системных команд")
        group, form, slot = classify(value) or ("personal", "fact", "")
        category, kind = category or group, kind or form
        if category not in CATEGORIES or kind not in KINDS:
            raise ValueError("Неизвестный тип записи")
        if kind == "temporary" and not expires_at:
            expires_at = (datetime.now(UTC) + timedelta(days=1)).isoformat()
        norm = normalize(value)
        now = utcnow()

        def write(c):
            c.execute("BEGIN IMMEDIATE")
            same = c.execute("SELECT * FROM profile_entries WHERE normalized=?", (norm,)).fetchone()
            key = entry_id or (same["id"] if same else new_id())
            if same and same["id"] != key:
                raise ValueError("Такая запись уже есть")
            old = c.execute("SELECT * FROM profile_entries WHERE id=?", (key,)).fetchone()
            if entry_id and not old:
                raise ValueError("Запись не найдена")
            if same and not (
                confirm or correct or entry_id or (same["status"] == "proposed" and not proposed)
            ):
                return dict(same)
            collisions = c.execute(
                """SELECT id FROM profile_entries WHERE slot=? AND slot<>'' AND id<>?
                AND status IN ('confirmed','conflict')""",
                (slot, key),
            ).fetchall()
            status = "confirmed"
            if not confirm and SENSITIVE.search(value):
                status = "conflict" if collisions else "proposed"
            elif not confirm and proposed and not collisions:
                status = "proposed"
            elif collisions:
                if confirm or (correct and len(collisions) == 1):
                    c.executemany(
                        "UPDATE profile_entries SET status='replaced',updated_at=? WHERE id=?",
                        [(now, r["id"]) for r in collisions],
                    )
                else:
                    status = "conflict"
            message = old["message_id"] if old and not message_id else message_id
            c.execute(
                """INSERT INTO profile_entries VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
                ON CONFLICT(id) DO UPDATE SET category=excluded.category,kind=excluded.kind,slot=excluded.slot,
                value=excluded.value,normalized=excluded.normalized,status=excluded.status,
                source=excluded.source,message_id=excluded.message_id,updated_at=excluded.updated_at,expires_at=excluded.expires_at""",
                (
                    key,
                    category,
                    kind,
                    slot,
                    value,
                    norm,
                    status,
                    source,
                    message,
                    now,
                    now,
                    expires_at,
                ),
            )
            return dict(c.execute("SELECT * FROM profile_entries WHERE id=?", (key,)).fetchone())

        return await self.db.run(write)

    async def delete(self, key):
        if not await self.db.execute("DELETE FROM profile_entries WHERE id=?", (key,)):
            raise ValueError("Запись не найдена")

    async def reset(self):
        def clear(c):
            c.execute("DELETE FROM profile_entries")
            c.execute("DELETE FROM task_experience")
            c.execute("""UPDATE profile_settings SET learning=0,telegram_id=NULL,generation=generation+1,
                      history_after=coalesce((SELECT max(created_at) FROM messages),'')""")

        await self.db.run(clear)

    async def overview(self):
        settings = await self.state()
        entries = await self.db.fetch_all("""SELECT e.*,m.created_at AS original_date,m.conversation_id
            FROM profile_entries e LEFT JOIN messages m ON m.id=e.message_id ORDER BY e.updated_at DESC""")
        # Compare a bounded recent window on the management screen only.
        recent = [r for r in entries if r["status"] in ("confirmed", "proposed")][:80]
        for i, row in enumerate(recent):
            for other in recent[i + 1 :]:
                if (
                    row["category"] == other["category"]
                    and SequenceMatcher(None, row["normalized"], other["normalized"]).ratio()
                    >= 0.82
                ):
                    row["similar"] = other["value"]
                    break
        return dict(
            settings=settings,
            telegram_ids=list(map(str, self.settings.telegram_allowed_user_ids)),
            entries=entries,
            history=await self.db.fetch_all(
                "SELECT * FROM profile_changes ORDER BY id DESC LIMIT 500"
            ),
            experience=await self.db.fetch_all(
                "SELECT * FROM task_experience ORDER BY created_at DESC LIMIT 200"
            ),
            stats=await self.db.fetch_one("""SELECT count(*) AS total,count(rating) AS rated,
                coalesce(sum(outcome='success'),0) AS successful FROM task_experience"""),
        )

    async def feedback(self, run_id, rating):
        if rating not in (-1, 1) or not await self.db.execute(
            "UPDATE task_experience SET rating=? WHERE run_id=?", (rating, run_id)
        ):
            raise ValueError("Запуск для оценки не найден")

    async def handle(self, text, message, state):
        raw = text.strip().rstrip(" .!?")
        low = raw.casefold().replace("ё", "е")
        chat = message["conversation_id"]
        source = message["transport"]
        ref = message["id"]
        if low in (
            "что ты знаешь обо мне",
            "что ты помнишь обо мне",
            "мой профиль",
            "покажи мои предпочтения",
        ):
            rows = await self.db.fetch_all(
                "SELECT * FROM profile_entries WHERE status='confirmed' ORDER BY updated_at DESC LIMIT 30"
            )
            return (
                "\n".join(
                    f"• {CATEGORIES[r['category']]} · {r['value']} ({r['source']}, {r['created_at'][:10]})"
                    for r in rows
                )
                or "В профиле нет подтверждённых записей."
            )
        if low in ("почему ты так решил", "почему ты так решила", "откуда ты это знаешь"):
            row = await self.db.fetch_one(
                """SELECT metadata_json FROM messages WHERE conversation_id=? AND role='assistant'
                AND created_at>(SELECT history_after FROM profile_settings) ORDER BY created_at DESC LIMIT 1""",
                (chat,),
            )

            data = json.loads(row["metadata_json"]) if row else {}
            refs = data.get("profile_ids", [])
            lines = []
            if refs:
                rows = await self.db.fetch_all(
                    "SELECT * FROM profile_entries WHERE id IN ("
                    + ",".join("?" for _ in refs)
                    + ") AND status='confirmed'",
                    refs,
                )
                lines = [f"{r['value']} · {r['source']} · {r['created_at'][:10]}" for r in rows]
            if data.get("route"):
                lines.append(data["route"])
            return (
                "В предыдущем ответе были доступны:\n" + "\n".join(lines)
                if lines
                else "Для предыдущего ответа нет зарегистрированных источников персонализации."
            )
        if low in (
            "больше так не делай",
            "плохой ответ",
            "не помогло",
            "хороший ответ",
            "помогло",
            "👍",
            "👎",
        ):
            last = await self.db.fetch_one(
                "SELECT run_id FROM task_experience WHERE conversation_id=? ORDER BY created_at DESC LIMIT 1",
                (chat,),
            )
            if not last:
                return "В этом диалоге нет сохранённого опыта для оценки. Уточните правило в разделе «Персонализация»."
            await self.feedback(
                last["run_id"], 1 if low in ("помогло", "хороший ответ", "👍") else -1
            )
            return "Оценка учтена для похожих запросов."
        if low.startswith("подтверждаю запись "):
            needle = normalize(raw[len("подтверждаю запись ") :])
            entry = await self.db.fetch_one(
                "SELECT * FROM profile_entries WHERE normalized=? AND status IN ('conflict','proposed')",
                (needle,),
            )
            if not entry:
                return "Повторите точный текст гипотезы после слов «Подтверждаю запись»."
            if entry["status"] == "conflict":
                return "Сравните записи и выберите нужную в разделе «Персонализация»."
            await self.save(
                entry["value"], entry_id=entry["id"], source=source, message_id=ref, confirm=True
            )
            return "Запись подтверждена."
        if low.startswith("забудь "):
            needle = normalize(raw[7:])
            if needle == "это":
                previous = await self.db.fetch_all(
                    """SELECT id,metadata_json FROM messages WHERE conversation_id=? AND id<>?
                       AND created_at>? ORDER BY created_at DESC LIMIT 2""",
                    (chat, ref, state["history_after"]),
                )
                matches = []
                if len(previous) == 2:
                    ids = json.loads(previous[0]["metadata_json"]).get("profile_ids", [])
                    if len(ids) == 1:
                        matches = [{"id": ids[0]}]
                    elif not ids:
                        matches = await self.db.fetch_all(
                            "SELECT id FROM profile_entries WHERE message_id=? AND status NOT IN ('expired','replaced')",
                            (previous[1]["id"],),
                        )
            else:
                matches = await self.db.fetch_all(
                    "SELECT id FROM profile_entries WHERE instr(normalized,?)>0 LIMIT 2", (needle,)
                )
            if len(matches) != 1:
                return "Уточните одну запись в разделе «Персонализация». Изменений нет."
            await self.delete(matches[0]["id"])
            return "Запись профиля удалена. Исходная переписка и старые резервные копии сохранены."
        if low in ("исправь информацию", "всегда делай вот так", "запомни"):
            return "Уточните новое значение, например «Исправь информацию, меня зовут Анна» или «Всегда отвечай списком»."
        explicit = re.match(
            r"^(запомни(?: это)?|исправь информацию|исправь|всегда делай вот так|больше так не делай)[\s,:—-]+(?:что\s+)?(.+)$",
            raw,
            re.I,
        )
        correction = False
        if low == "запомни это":
            prev = await self.db.fetch_one(
                """SELECT * FROM messages WHERE conversation_id=? AND role='user' AND id<>?
                AND created_at>? ORDER BY created_at DESC LIMIT 1""",
                (chat, ref, state["history_after"]),
            )
            if not prev or "untrusted" in prev["metadata_json"] or prev["transport"] != source:
                return "Напишите явно, что нужно запомнить."
            raw, ref = prev["content"], prev["id"]
        elif explicit:
            verb, raw = explicit.groups()
            correction = verb.casefold().startswith("исправь")
            if verb.casefold().startswith("всегда"):
                raw = "Всегда " + raw
            if verb.casefold().startswith("больше"):
                raw = "Больше не " + raw
        if re.search(
            r"\b(создай|добавь|напомни|поставь|запланируй)\b", raw, re.I
        ) and not raw.casefold().startswith(("всегда ", "никогда ", "больше не ")):
            return None
        if re.search(r"присылай|по расписанию|автоматизац|уведомляй|проверяй", raw, re.I):
            return None
        parsed = classify(raw)
        manual = bool(explicit or low == "запомни это" or (parsed and parsed[1] == "rule"))
        if not manual and (
            not state["learning"] or not parsed or "?" in text or "\n" in text or len(text) > 200
        ):
            return None
        if explicit and explicit[1].casefold() == "исправь" and not parsed:
            return None
        if correction and (not parsed or not parsed[2]):
            return "Для замены неоднозначного факта выберите запись в разделе «Персонализация»."
        proposed = not manual and (
            parsed[1] == "fact"
            or bool(re.search("кажется|наверное|возможно|можно|мне удобнее", low))
        )
        row = await self.save(
            raw, source=source, message_id=ref, correct=correction, proposed=proposed
        )
        hint = {
            "proposed": " Чтобы принять, скажите «Подтверждаю запись» и повторите текст.",
            "conflict": " Сравните записи в разделе «Персонализация».",
        }
        return f"{STATES[row['status']]} · {row['value']}." + hint.get(row["status"], "")
