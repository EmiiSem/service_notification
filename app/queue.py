async def enqueue_send(
    arq,
    notification_id: str,
    generation: int,
    attempt: int,
    defer_seconds: int | None,
) -> None:
    kwargs = {
        "_job_id": f"send:{notification_id}:{generation}:{attempt}",
    }
    if defer_seconds:
        kwargs["_defer_by"] = defer_seconds
    try:
        job = await arq.enqueue_job("send_notification", notification_id, **kwargs)
    except Exception as exc:
        if exc.__class__.__name__ == "JobAlreadyExists":
            return
        raise
    if job is None:
        return
