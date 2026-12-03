"""Dispatch a gate-frozen Odoo review and accept a verdict from its assigned bundle."""
import json
import re
import threading

TOKEN = re.compile(r"[a-f0-9]{32}")
LOCK = threading.RLock()


def read(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def save(path, data):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=True) + "\n")
    tmp.replace(path)


def frozen(folder, author):
    if not isinstance(author, str) or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,99}", author):
        raise ValueError("Invalid author bundle")
    record = read(folder / (author + ".json"))
    if record.get("author") != author or not TOKEN.fullmatch(record.get("id", "")):
        raise ValueError("This bundle has no ready review. Run bctl review-ready from its container.")
    return record


def brief(record):
    lines = [f"Independent review requested by {record['author']}. Review all these revisions together.",
             "Work from scratch, without reading the author session, PR comments or later commits."]
    for repo, item in sorted(record["revisions"].items()):
        lines.append(f"{repo} (target {item['target']} at {item['target_head']}): {item['base']}..{item['head']}")
    lines.extend(["Run bctl build if the review bundle has no worktree yet. In each repository verify the",
                  "recorded commits with git cat-file and use isolated checkouts at those exact heads.",
                  "Check that git merge-base --all TARGET_HEAD HEAD returns the recorded base. If a commit",
                  "is unavailable or the range differs, report the gap and leave the review challenged.",
                  "Check callers across the linked repositories.",
                  "Trace changed APIs to their definitions. Check that ordering tests detect a missing event",
                  "and reversed events. Record tests run, evidence and missing coverage. Mark results with",
                  "unpinned runtime dependencies unverified. Do not edit the author checkout.",
                  "Save the verdict in a file. Submit it using",
                  f"bctl review-verdict {record['author']} {record['id']} agree --file FILE",
                  "Use challenge for an outstanding finding. The author sees the verdict in bctl review-status.",
                  "Read the delivery card with hok-answer bN. Discuss challenges with the author. Escalate unresolved",
                  "disagreements to Seb on a hok question card and read his answer before concluding."])
    return "\n".join(lines)


def start(folder, author, ticket, launch):
    with LOCK:
        record = frozen(folder, author)
        if ticket != record["id"]:
            raise ValueError("A newer ready review replaced this request")
        path = folder / (ticket + ".dispatch")
        dispatch = read(path)
        if dispatch.get("reviewer") == record["reviewer"]:
            return dispatch
        answer = launch(record, brief(record))
        if answer.get("bundle") != record["reviewer"] or not ("queued" in answer or answer.get("started") or answer.get("dispatched")):
            raise ValueError("Bundle-ctl did not confirm the requested reviewer")
        dispatch = {"id": ticket, "reviewer": record["reviewer"], "receipt": answer}
        save(path, dispatch)
        return dispatch


def status(folder, author):
    record = frozen(folder, author)
    key = record["id"]
    return {"id": key, "revisions": record["revisions"],
            "dispatch": read(folder / (key + ".dispatch")), "verdict": read(folder / (key + ".verdict"))}


def waiting(folder):
    """The ready reviews dispatched to their reviewer and with no verdict yet, by reviewer bundle."""
    reviews = {}
    for path in folder.glob("*.json"):
        record = read(path)
        key = record.get("id", "")
        if (
            path.stem == record.get("author")
            and TOKEN.fullmatch(key)
            and read(folder / (key + ".dispatch")).get("reviewer") == record.get("reviewer")
            and not (folder / (key + ".verdict")).exists()
        ):
            reviews[record["reviewer"]] = record
    return reviews


def decide(folder, caller, author, ticket, decision, report, deliver):
    with LOCK:
        record = frozen(folder, author)
        if (
            ticket != record["id"]
            and TOKEN.fullmatch(str(ticket))
            and read(folder / (ticket + ".dispatch")).get("reviewer") == caller
        ):
            raise ValueError(
                f"Review {ticket} is replaced: {author} was marked ready again since, and another"
                " reviewer bundle has its new revisions. This verdict is not needed: end your run on it"
            )
        if caller == author or caller != record["reviewer"] or ticket != record["id"]:
            raise ValueError("Only the assigned reviewer of this ready revision can post its verdict")
        if read(folder / (ticket + ".dispatch")).get("reviewer") != caller:
            raise ValueError("The reviewer has no confirmed dispatch")
        if decision not in ("agree", "challenge") or not isinstance(report, str) or not report.strip():
            raise ValueError("A verdict needs agree or challenge and a report")
        if len(report.encode()) > 24000:
            raise ValueError("The verdict exceeds 24000 bytes")
        verdict = {"reviewer": caller, "id": ticket, "decision": decision, "report": report.strip()}
        path = folder / (ticket + ".verdict")
        previous = read(path)
        if all(previous.get(field) == value for field, value in verdict.items()) and previous.get("delivery"):
            return previous
        ranges = [f"{repo} {r['base']}..{r['head']}" for repo, r in sorted(record['revisions'].items())]
        task = "\n".join([f"Independent bundle review {ticket}: {decision}", *ranges, "", report.strip()])
        verdict["delivery"] = deliver(author, task)
        save(path, verdict)
        return verdict
