def window(messages, start, limit):
    """Keep the current request and whole call/result groups. No orphaned tool IDs.

    Bound historical material before dropping recent evidence. The original
    conversation and result objects remain intact for logging and verification.
    """
    remaining = max(0, limit * 3 - 8000 - len(messages[0]["content"]) - len(messages[start]["content"]))
    chosen = []
    end = len(messages)
    for i in range(end - 1, 0, -1):
        if i == start or messages[i]["role"] == "tool":
            continue
        batch = messages[i:end] if i > start else messages[i:i+1]
        size  = sum(len(str(m)) for m in batch)
        if size <= remaining or (i > start and end == len(messages)):
            chosen.append((i, batch))
            remaining -= size
        end = i
    chosen.append((start, [messages[start]]))
    return [messages[0], *(m for _, batch in sorted(chosen) for m in batch)]
