import asyncio

from common.types.security import EventType, Result, Severity
from security.monitoring.audit import AuditLogger
from security.persistence.database import SecurityDatabase
from security.persistence.repository import SecurityRepository


async def test_batched_audit_commits_before_notifying_and_preserves_cancelled_event(tmp_path):
    database = SecurityDatabase(tmp_path / "security" / "events.db")
    audit = AuditLogger(tmp_path / "audit.jsonl", repository=SecurityRepository(database))
    published = []
    durable_counts = []

    def listener(event):
        durable_counts.append(database.run(lambda db: db.execute(
            "SELECT count(*) FROM audit_events WHERE event_id = ?", (event.event_id,)
        ).fetchone()[0]))
        published.append(event.request_id)

    audit.add_listener(listener)
    args = (EventType.AUTH_FAILURE, "client", Severity.WARNING, Result.REJECTED)
    try:
        tasks = [asyncio.create_task(audit.log_security_event_batched(*args, str(i))) for i in range(8)]
        await asyncio.sleep(0)
        tasks[0].cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await audit.drain()
        assert published == [str(i) for i in range(8)]
        assert durable_counts == [1] * 8
        assert len(list(audit.read_events(audit.path))) == 8
    finally:
        await audit.drain()
        audit.close()
        database.close()
