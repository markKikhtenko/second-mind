"""Persist delivery intent with the result, publish to Outbox in a second transaction."""

import json
from datetime import timedelta
from uuid import uuid4

from .automation_rules import window, zone


def enqueue(conn, c, aid, rid, body, now, error=False):
    key = (aid, "error" if error else c.source, body)
    if conn.execute(
        """UPDATE notifications SET merged=merged+1 WHERE automation_id=? AND category=?
                   AND body=? AND sent_at IS NULL AND archived=0 AND channels=? AND recipient=?""",
        (*key, json.dumps(c.channels), c.recipient),
    ).rowcount:
        return
    conn.execute(
        """INSERT INTO notifications(id,automation_id,category,body,run_id,importance,created_at,channels,recipient)
        VALUES(?,?,?,?,?,?,?,?,?)""",
        (
            str(uuid4()),
            *key,
            rid,
            c.importance,
            now.isoformat(),
            json.dumps(c.channels),
            c.recipient,
        ),
    )


class Notifications:
    def __init__(self, core):
        self.core = core
        self.db = core.db

    async def dispatch(self, now, opts):
        quiet = window(
            now.astimezone(zone(opts.timezone)).strftime("%H:%M"), opts.quiet_start, opts.quiet_end
        )
        stamp = now.isoformat()

        def send(conn):
            conn.execute("BEGIN IMMEDIATE")
            count, last = conn.execute(
                "SELECT count(*),max(sent_at) FROM notifications WHERE sent_at>?",
                ((now - timedelta(hours=1)).isoformat(),),
            ).fetchone()
            for (
                item
            ) in conn.execute("""SELECT * FROM notifications WHERE sent_at IS NULL AND archived=0
                    ORDER BY importance DESC,created_at LIMIT 100""").fetchall():
                channels = set(json.loads(item["channels"])) & set(opts.channels)
                urgent = opts.urgent_override and item["importance"] == 3
                if item["importance"] < opts.importance or not channels:
                    conn.execute("UPDATE notifications SET archived=1 WHERE id=?", (item["id"],))
                    continue
                if (
                    (quiet and not urgent)
                    or count >= opts.hourly
                    or (last and last > (now - timedelta(seconds=opts.spacing)).isoformat())
                ):
                    continue
                if "telegram" in channels and not self.core.settings.telegram_enabled:
                    channels.discard("telegram")
                    if not channels:
                        continue
                recipient = item["recipient"]
                if item["category"]=="workspace" and recipient!=conn.execute("SELECT telegram_id FROM profile_settings").fetchone()[0]:
                    channels.discard("telegram")
                outbox = None
                if "telegram" in channels and recipient in map(
                    str, self.core.settings.telegram_allowed_user_ids
                ):
                    outbox = "automation:" + item["id"]
                    conn.execute(
                        """INSERT INTO telegram_outbox(id,chat_id,recipient_id,markdown_text,next_attempt_at,created_at,updated_at)
                      VALUES(?,?,?,?,?,?,?)""",
                        (outbox, recipient, recipient, item["body"], stamp, stamp, stamp),
                    )
                conn.execute(
                    "UPDATE notifications SET sent_at=?,outbox_id=?,desktop_pending=?,channels=? WHERE id=?",
                    (
                        stamp,
                        outbox,
                        bool(channels & {"tray", "desktop"}),
                        json.dumps(sorted(channels)),
                        item["id"],
                    ),
                )
                count += 1
                last = stamp

        await self.db.run(send)

    async def recent(self):
        return await self.db.fetch_all("""SELECT n.*,o.status AS telegram_status,o.attempts FROM notifications n
          LEFT JOIN telegram_outbox o ON n.outbox_id=o.id WHERE archived=0 AND sent_at IS NOT NULL ORDER BY created_at DESC LIMIT 100""")

    async def pop(self):
        def claim(conn):
            conn.execute("BEGIN IMMEDIATE")
            rows = conn.execute(
                "SELECT id,body,channels FROM notifications WHERE archived=0 AND desktop_pending=1 ORDER BY created_at LIMIT 5"
            ).fetchall()
            conn.executemany(
                "UPDATE notifications SET desktop_pending=0 WHERE id=?", [(r[0],) for r in rows]
            )
            return [dict(r) for r in rows]

        return await self.db.run(claim)
