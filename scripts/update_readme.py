#!/usr/bin/env python3
"""Rebuild README.md from Jobbie's public 2027 new grad feed.

Standard library only. Designed to be run by a scheduled GitHub Action:

* fetches https://api.jobbie.bot/public/new-grad.json with a descriptive
  User-Agent and, when a previous ETag is on disk, an If-None-Match header;
* on 304 Not Modified, a network error, a non-200 status, a malformed body or
  an empty list, it prints why and exits 0 WITHOUT touching README.md, so an
  upstream hiccup never fails the workflow or blanks the list;
* otherwise it renders the tables and writes README.md only when the rendered
  text actually differs from what is on disk, and stores the new ETag.

Run it against a local fixture to check the rendering without the network:

    python3 -I scripts/update_readme.py --from fixtures/sample.json --readme /tmp/README.md
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import urllib.error
import urllib.request

DEFAULT_URL = "https://api.jobbie.bot/public/new-grad.json"
REPO_URL = "https://github.com/jobbie-bot/2027-New-Grad-Tech-Roles"
INTERNSHIPS_REPO_URL = "https://github.com/jobbie-bot/Summer-2027-Tech-Internships"
# Images in table cells are addressed absolutely: GitHub renders the README
# in light and dark themes, and a black mark disappears on dark, so each image
# is a <picture> with a variant per theme.
ASSET_URL = "https://raw.githubusercontent.com/jobbie-bot/2027-New-Grad-Tech-Roles/main/assets/"
USER_AGENT = f"jobbie-new-grad-2027-readme/1.0 (+{REPO_URL})"
JOBBIE_URL_PREFIX = "https://jobbie.bot/"
# getajob.now is Jobbie's short, memorable domain; it redirects to jobbie.bot
# keeping both the path and the query string, so every CTA goes through it.
CTA_BASE = "https://getajob.now/"
UTM = "utm_source=github&utm_medium=readme&utm_campaign=new_grad_2027_list"
# Landing page CTAs; utm_content says which one was clicked.
CTA_URL = CTA_BASE + "?" + UTM + "&utm_content={where}"
# The Apply button: sign up with the job remembered, so it is waiting in the
# new account's saved jobs (the app saves it once the account exists).
APPLY_URL = CTA_BASE + "register?job={id}&" + UTM + "&utm_content=row_apply"
PUBLIC_ID = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
TIMEOUT_SECONDS = 30
# Bump whenever the filter or the rendered layout changes, so the next run
# re-renders even if the feed's ETag has not moved.
RENDER_VERSION = "2"
# GitHub truncates Markdown READMEs past 512 KiB (524,288 bytes). Keep README.md
# comfortably below that ceiling so every table and the FAQ render natively.
MAX_README_BYTES = 450_000

# The feed lists live US 2027 new grad roles Jobbie can auto-apply to. Each
# title lands in exactly one section, tech first.
STRONG_TECH = re.compile(
    r"software|engineer|developer|programm|data scien|data engineer|data analy|"
    r"machine learning|\bml\b|\bai\b|artificial intelligence|\bnlp\b|computer vision|"
    r"security|cyber|hardware|firmware|embedded|fpga|asic|silicon|\bsoc\b|\bcpu\b|\bgpu\b|"
    r"risc|chip|semiconductor|quant|devops|\bsre\b|site reliability|cloud|infrastructure|"
    r"backend|back-end|frontend|front-end|full[- ]?stack|\bios\b|android|web dev|"
    r"information technology|information systems|network|robotic|autonom|computer|"
    r"electrical|electronic|mechatronic|controls|signal|\brf\b|wireless|database|sql|python|java|"
    r"test engineer|validation engineer|verification|sales engineer|technical program|\btpm\b|"
    r"game dev|application development|research scientist|statistic|simulation|\bgis\b|compiler|perception|desktop support|"
    r"web design|tableau|product manag|product design|forward deployed|\bfde\b|\bamts\b|\bswe\b|\bsde\b|"
    r"technology development|\btdp\b|computational scientist",
    re.I,
)
TECH_HINT = re.compile(
    r"\bdata\b|analytics|\bbi\b|business intelligence|platform|mobile|\bux\b|\bui\b|"
    r"product design|\bit\b|systems|technology|technical|\btech\b|modeling|\bqa\b|solutions|game",
    re.I,
)
NON_TECH = re.compile(
    r"marketing|communications|\bpr\b|public relations|brand|social media|content creat|"
    r"clinical|nurs|pharm|medical|patient|therap|counsel|social work|behavior|"
    r"accounting|audit|\btax\b|finance|financial|underwrit|actuar|claims?\b|"
    r"\bhr\b|human resources|recruit|talent|people ops|payroll|"
    r"legal|paralegal|compliance|contracts?\b|procurement|purchasing|"
    r"sales|account manage|customer success|customer service|retail|merchandis|"
    r"leasing|real estate|property|construction|facilities|"
    r"supply chain|logistics|warehouse|operations|project management|program management|"
    r"event|hospitality|culinary|food|tour|sustainability|environmental|"
    r"teach|education|curriculum|admissions|student affairs|"
    r"graphic design|video|photograph|journalis|editorial|copywrit|"
    r"strategy|consult|business development|business analyst|business operations|"
    r"skillbridge|insurance|banking|wealth|investment|equity research|investor|"
    r"chemistry|biology|material science|\blab\b|laboratory|protein|cell line|quality technician|metrology|"
    r"formulation|drug|genomic|hair care",
    re.I,
)


def is_tech(title: str) -> bool:
    if STRONG_TECH.search(title):
        return True
    return bool(TECH_HINT.search(title)) and not NON_TECH.search(title)


MARKETING = re.compile(
    r"marketing|brand|communications|public relations|\bpr\b|advertis|social media|social content|"
    r"content|media|video|photo|graphic|creative|design|broadcast|journalis|editorial|copywrit|"
    r"merchandis|ecommerce|e-commerce|growth",
    re.I,
)
FINANCE = re.compile(
    r"financ|accounting|audit|\btax\b|banking|investment|equity research|fp&a|underwrit|actuar|"
    r"billing|treasury",
    re.I,
)
SCIENCE_HEALTH = re.compile(
    r"clinical|nurs|pharm|medical|medicine|patient|therap|counsel|social work|behavior|health|"
    r"case management|science|scientist|chemi|biolog|bioinformatic|bioprocess|biotech|genomic|"
    r"molecular|protein|cell\b|cell line|drug|formulation|analytical|\blab\b|laboratory|"
    r"regulatory|r&d|research|optic|physics|environmental|energy|sustainability|ecolog|"
    r"neuro|immunolog|physiolog|in vivo|toxicolog|quality|metrology",
    re.I,
)
BUSINESS = re.compile(
    r"invest|wealth|capital|insurance|claims?\b|risk|credit|economic|consult|strategy|business|"
    r"operations|supply chain|logistics|procurement|purchasing|project|program|product|"
    r"sales|account|partnership|customer|commercial|real estate|leasing|property|retail|"
    r"analyst|management|trainee|rotational",
    re.I,
)

# (key, short name for the in-section CTA, heading, blurb).
SECTIONS = [
    ("tech", "tech", "Software Engineering, AI/ML, Data & Tech New Grad Roles",
     "Full-time 2027 new grad roles in software engineering (SWE), AI/ML, data science, "
     "cybersecurity, hardware, robotics, quant, cloud, IT and product."),
    ("business", "finance & business", "Finance, Business & Operations New Grad Roles",
     "Full-time 2027 new grad roles in banking, finance, accounting, consulting, rotational "
     "programs, sales, supply chain, operations and strategy."),
    ("marketing", "marketing & design", "Marketing, Media & Design New Grad Roles",
     "Full-time 2027 new grad roles in marketing, brand, communications, content, media and design."),
    ("science", "science & research", "Science, Biotech & Research New Grad Roles",
     "Full-time 2027 new grad roles in R&D, biotech, pharma, environmental, materials and lab science."),
    ("other", "", "More 2027 New Grad Roles: HR, Legal, Policy & Other",
     "Everything else: people & HR, recruiting, legal, policy, community and nonprofit new grad roles."),
]


def category(title: str) -> str:
    if is_tech(title):
        return "tech"
    if MARKETING.search(title):
        return "marketing"
    if FINANCE.search(title):
        return "business"
    if SCIENCE_HEALTH.search(title):
        return "science"
    if BUSINESS.search(title):
        return "business"
    return "other"


def github_anchor(heading: str) -> str:
    """The id GitHub gives a Markdown heading, so the contents links resolve."""
    slug = re.sub(r"[^\w\- ]", "", heading.lower())
    return slug.replace(" ", "-")


def cta_url(where: str) -> str:
    return CTA_URL.format(where=where)


HEADER = """<p align="center">
  <a href="{cta_logo}">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="assets/jobbie-lockup-on-dark.png">
      <img src="assets/jobbie-lockup.png" alt="Jobbie: AI that applies to jobs for you" width="170">
    </picture>
  </a>
</p>

<h1 align="center">2027 New Grad Tech &amp; Early Career Roles</h1>

<p align="center">
  <b>{count} open US 2027 new grad roles</b> in software engineering, AI/ML, data science,
  hardware, quant, finance, consulting, product and more, newest first.<br>
  Updated every 6 hours. Every row links to the real posting on the employer's own careers site.
</p>

<p align="center">
  <a href="{cta_hero}">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="assets/cta-on-dark.svg">
      <img src="assets/cta.svg" alt="Apply to every 2027 new grad role with Jobbie" height="48">
    </picture>
  </a>
  <br>
  <sub>Free to start at <a href="{cta_hero_text}"><b>getajob.now</b></a>. Jobbie tailors your resume and submits the applications for you.</sub>
</p>

<p align="center">
  <sub>⭐ <b>Star this repo</b> to track every 2027 new grad opening all season · 🧭 Looking for internships? See our sister repo: <a href="{internships_repo}"><b>Summer-2027-Tech-Internships</b></a>.</sub>
</p>

## Contents

{toc}
- [Apply to all of these in one click](#apply-to-all-of-these-in-one-click)
- [Summer 2027 Internships (Sister Repo)]({internships_repo})
- [FAQ](#faq)

## Apply to all of these in one click

New grad recruiting moves fast, and every opening asks you to re-type the same resume into
another Workday or Greenhouse form. [**Jobbie**]({cta_about}) is an AI job-search agent
that does it for you:

1. **Tell it what you want:** roles, locations, target salary, start date.
2. **It finds matches** across Greenhouse, Lever, Workday, Ashby, SmartRecruiters, Workable
   and more, including every posting on this list.
3. **It applies for you:** tailors your resume to each posting, answers the application
   questions and submits directly on the employer's own careers site.
4. **You get the interviews:** invitations and offers land in one inbox, and Autopilot
   keeps applying while you sleep.

**👉 [Start applying at getajob.now]({cta_about_button})**, or press the **Apply** button
on any row below: it creates your account with that 2027 new grad role already saved.

"""

SECTION_CTA = (
    "\n> 💡 **Don't fill these out one by one.** "
    "[Let Jobbie apply to every {short}2027 new grad role for you →]({url})\n"
)

FOOTER = """
---

## FAQ

**When do 2027 New Grad roles open?**
Big tech, quant firms, defense primes, banks and rotational programs start opening Class of
2027 full-time roles in summer/fall 2026 and continue rolling through spring 2027. Most roles
review applications on a rolling basis, so applying early matters. [Star this repo]({repo}) to
keep fresh openings one click away.

**Looking for Summer 2027 Internships too?**
Check out our sister repository: [Summer-2027-Tech-Internships]({internships_repo}).

**How often is this list updated?**
Every 6 hours, automatically, from Jobbie's live auto-apply feed. Nothing is hand-edited,
duplicates are collapsed, and filled or expired postings drop off on their own.

**Which roles are included?**
Live US full-time 2027 new grad, university graduate, campus hire, early-career and rotational
development program roles across tech (software engineering, AI/ML, data, security, hardware,
robotics, quant, product), finance/business, marketing/design, science/research and more —
strictly excluding internships, co-ops, senior/mid-level roles and past-year cohorts.

**How can I apply to more 2027 new grad roles faster?**
Use [Jobbie]({cta_faq}). It tailors your resume to each posting and submits applications for
you on the employer's own site, so you can apply to every matching role here in minutes
instead of weeks.

**I spotted a problem with a row.**
Open an issue and include the link.

---

<p align="center">
  <a href="{cta_footer}"><b>Get hired faster: let Jobbie apply for you at getajob.now →</b></a>
</p>

Last refreshed: **{refreshed}** · {count} postings · Powered by [Jobbie]({cta_powered})

Want this data for your own project? The feed is public: `{url}`
(JSON, cached for 10 minutes, supports `ETag` / `If-None-Match`, rate-limited to
30 requests per minute per IP, please send a descriptive `User-Agent`).
"""

TABLE_HEAD = "| Company | Role | Location | Posted | Link | Apply with Jobbie |\n|---|---|---|---|---|:---:|\n"


def log(msg: str) -> None:
    print(msg, file=sys.stderr)


def fetch(url: str, etag: str | None) -> tuple[int, bytes, str | None]:
    """GET the feed. Returns (status, body, etag). Raises on transport errors."""
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if etag:
        headers["If-None-Match"] = etag
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_SECONDS) as resp:
            return resp.status, resp.read(), resp.headers.get("ETag")
    except urllib.error.HTTPError as err:
        return err.code, b"", err.headers.get("ETag") if err.headers else None


def escape_cell(text: str) -> str:
    """Make arbitrary text safe inside a Markdown table cell."""
    text = " ".join(str(text or "").split())
    return text.replace("\\", "\\\\").replace("|", "\\|").replace("[", "\\[").replace("]", "\\]")


def posted_date(value: str) -> str:
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).date().isoformat()
    except (TypeError, ValueError):
        return ""


def clean_jobs(payload: dict, tech_only: bool = False) -> list[dict]:
    """Keep only well-formed rows that link to jobbie.bot, each tagged with its section."""
    jobs = payload.get("jobs")
    if not isinstance(jobs, list):
        raise ValueError("payload has no 'jobs' list")
    out = []
    for job in jobs:
        if not isinstance(job, dict):
            continue
        url = str(job.get("url", "")).strip()
        title = str(job.get("title", "")).strip()
        company = str(job.get("company", "")).strip()
        if not (url.startswith(JOBBIE_URL_PREFIX) and title and company):
            continue
        row = dict(job)
        apply_url = str(row.get("apply_url", "")).strip()
        row["_job_url"] = apply_url if apply_url.startswith("https://") else url
        job_id = str(row.get("id", "")).strip().lower()
        row["_apply_url"] = APPLY_URL.format(id=job_id) if PUBLIC_ID.match(job_id) else url
        row["_category"] = category(title)
        if tech_only and row["_category"] != "tech":
            continue
        out.append(row)
    return out


def render_row(job: dict) -> str:
    salary = str(job.get("salary", "")).strip()
    if not any(ch.isdigit() for ch in salary):
        salary = ""
    role = escape_cell(job["title"])
    if salary:
        role += f" · {escape_cell(salary)}"
    apply_cell = f'<a href="{job["_apply_url"]}"><img src="assets/apply-badge.svg" height="24" alt="Apply"></a>'
    return "| {company} | {role} | {location} | {posted} | [Listing]({link}) | {apply} |".format(
        company=escape_cell(job["company"]),
        role=role,
        location=escape_cell(job.get("location", "")) or "—",
        posted=posted_date(job.get("posted_at", "")) or "—",
        link=job["_job_url"],
        apply=apply_cell,
    )


def _render_once(payload: dict, jobs: list[dict], feed_url: str, total_available: int) -> str:
    groups = {key: [] for key, *_ in SECTIONS}
    for job in jobs:
        groups[job["_category"]].append(job)

    toc, body = [], []
    for key, short, heading, blurb in SECTIONS:
        rows = groups[key]
        if not rows:
            continue
        toc.append(f"- [{heading}](#{github_anchor(heading)}) ({len(rows)})")
        body.append(f"## {heading}\n\n{blurb} **{len(rows)} open.**\n")
        body.append(SECTION_CTA.format(short=f"{short} " if short else "", url=cta_url(f"section_{key}")))
        body.append("\n" + TABLE_HEAD + "\n".join(render_row(job) for job in rows) + "\n\n")

    if len(jobs) < total_available:
        body.append(
            f"> Showing the **{len(jobs)} newest** of **{total_available}** live 2027 new grad roles "
            f"to stay within GitHub's 512 KB README rendering limit — browse all openings live on "
            f"[Jobbie]({cta_url('overflow')}).\n\n"
        )

    refreshed = payload.get("generated_at") or dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    header = HEADER.format(
        count=total_available,
        toc="\n".join(toc),
        cta_logo=cta_url("logo"),
        cta_hero=cta_url("hero_button"),
        cta_hero_text=cta_url("hero_text"),
        cta_about=cta_url("about"),
        cta_about_button=cta_url("about_button"),
        internships_repo=INTERNSHIPS_REPO_URL,
    )
    footer = FOOTER.format(
        refreshed=refreshed,
        count=total_available,
        url=feed_url,
        repo=REPO_URL,
        internships_repo=INTERNSHIPS_REPO_URL,
        cta_faq=cta_url("faq"),
        cta_footer=cta_url("footer"),
        cta_powered=cta_url("powered_by"),
    )
    return header + "".join(body) + footer


def render(payload: dict, jobs: list[dict], feed_url: str, max_bytes: int = MAX_README_BYTES) -> str:
    """Render README.md, staying strictly under GitHub's 512 KiB rendering cap."""
    total = len(jobs)
    text = _render_once(payload, jobs, feed_url, total)
    if len(text.encode("utf-8")) <= max_bytes or not jobs:
        return text
    # Binary-search the largest newest prefix that fits within max_bytes.
    lo, hi = 1, len(jobs)
    best = _render_once(payload, jobs[:1], feed_url, total)
    while lo <= hi:
        mid = (lo + hi) // 2
        cand = _render_once(payload, jobs[:mid], feed_url, total)
        if len(cand.encode("utf-8")) <= max_bytes:
            best = cand
            lo = mid + 1
        else:
            hi = mid - 1
    return best


def read_text(path: str) -> str | None:
    try:
        with open(path, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        return None


def write_text(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default=DEFAULT_URL, help="feed URL (default: %(default)s)")
    ap.add_argument("--from", dest="fixture", help="read the payload from this JSON file instead of the network")
    ap.add_argument("--readme", default="README.md", help="file to (re)write (default: %(default)s)")
    ap.add_argument("--etag-file", default=".cache/etag", help="where the last ETag is stored (default: %(default)s)")
    ap.add_argument("--allow-empty", action="store_true", help="write the README even when the feed lists zero jobs")
    ap.add_argument("--tech-only", action="store_true", help="list only the tech section, not every new grad role")
    args = ap.parse_args(argv)

    new_etag = None
    if args.fixture:
        with open(args.fixture, encoding="utf-8") as fh:
            body = fh.read().encode("utf-8")
    else:
        stored = (read_text(args.etag_file) or "").strip().split(" ", 1)
        stored_etag = stored[1] if len(stored) == 2 and stored[0] == RENDER_VERSION else None
        try:
            status, body, new_etag = fetch(args.url, stored_etag)
        except (urllib.error.URLError, OSError, TimeoutError) as err:
            log(f"skip: could not reach {args.url}: {err}")
            return 0
        if status == 304:
            log("skip: feed unchanged (304 Not Modified)")
            return 0
        if status != 200:
            log(f"skip: feed answered HTTP {status}")
            return 0

    try:
        payload = json.loads(body.decode("utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("payload is not a JSON object")
        jobs = clean_jobs(payload, tech_only=args.tech_only)
    except (ValueError, UnicodeDecodeError) as err:
        log(f"skip: feed body is malformed: {err}")
        return 0

    if not jobs and not args.allow_empty:
        log("skip: feed listed no usable jobs; keeping the current README")
        return 0

    text = render(payload, jobs, args.url)
    if read_text(args.readme) == text:
        log(f"no change: {len(jobs)} postings, README already current")
    else:
        write_text(args.readme, text)
        log(f"wrote {args.readme}: {len(jobs)} postings")
    if new_etag:
        write_text(args.etag_file, RENDER_VERSION + " " + new_etag.strip() + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
