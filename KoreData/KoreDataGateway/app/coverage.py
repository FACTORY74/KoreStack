"""Expose aggregate inventory from the gateway's existing service-card refresh.

Never query the underlying databases here. In particular, counting reference
articles can require a table scan. Missing counts mean unknown, not zero.
"""

METRICS = {
    "feeds":     "total_entries",
    "library":   "total_books",
    "reference": "total_articles",
    "rag":       "total_chunks",
    "scrape":    "pages",
}


def register_coverage(app, cards):
    @app.get("/api/coverage", summary="Cached local source counts for capability assessment")
    async def coverage():
        counts = {}
        for card in cards():
            key = METRICS.get(card.get("slug"))
            if key and card.get("healthy"):
                value = (card.get("stats") or {}).get(key)
                if type(value) is int and value >= 0:
                    counts[key] = value
        return {"counts": counts}
