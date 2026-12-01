#!/usr/bin/env python3
"""
WizLeads REST API Client (https://api.wizleads.io)

Supports:
- AI Search (plain-language Profile Search & Company Search over live LinkedIn Sales Navigator)
- Sales Navigator URL Search Preview & Scraping Tasks (salesnav-profile, salesnav-company)
- Work Email Finder (/email/find-email) & Personal Email Finder (/email/find-personal-email)
- Email Verification (/email/verify-email)
- Mobile Phone Number Finder (/public/phone-number)
- Profile Enrichment (/public/enrich/profile)
- Company Enrichment & LinkedIn ID Resolution (/public/enrich/company, /public/company-linkedin-id)

Authentication: x-api-key header
Rate limit: 10 req/s max (enforced internally with a thread-safe limiter at ~8 req/s)
"""
from __future__ import annotations

import csv
import io
import logging
import os
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
from urllib.parse import urlparse

import requests

logger = logging.getLogger("wizleads_client")
if not logger.handlers:
    h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("[%(asctime)s] [%(levelname)s] [WizLeads] %(message)s"))
    logger.addHandler(h)
logger.setLevel(logging.INFO)

WIZLEADS_BASE_URL = "https://api.wizleads.io"


class WizLeadsCreditError(Exception):
    """Raised on HTTP 401 (Invalid key) or 402 (Insufficient credits) from WizLeads."""

    def __init__(self, message: str, status_code: int = 402):
        self.message = message
        self.status_code = status_code
        super().__init__(message)


class _RateLimiter:
    """Thread-safe rate limiter keeping calls well under WizLeads' 10 req/s limit."""

    def __init__(self, min_interval: float = 0.14):
        self.min_interval = min_interval
        self._lock = threading.Lock()
        self._last_ts = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            delta = now - self._last_ts
            if delta < self.min_interval:
                time.sleep(self.min_interval - delta)
            self._last_ts = time.monotonic()


_RATE_LIMITER = _RateLimiter(0.14)


def clean_domain_or_website(raw: str) -> str:
    s = (raw or "").strip()
    if not s:
        return ""
    if "://" in s:
        try:
            parsed = urlparse(s)
            host = parsed.netloc or parsed.path.split("/")[0]
            return re.sub(r"^www\.", "", host, flags=re.I).strip()
        except Exception:
            pass
    s = re.sub(r"^www\.", "", s, flags=re.I).split("/")[0].strip()
    return s


def extract_linkedin_urn(li_url: str) -> Optional[str]:
    """Extracts Sales Navigator ACwAA... or LinkedIn ACoAA... URN if present."""
    if not li_url:
        return None
    m = re.search(r"(AC[wo]AA[A-Za-z0-9_-]+)", li_url)
    return m.group(1) if m else None


def normalize_linkedin_profile_input(li_url: str) -> str:
    """Normalizes a LinkedIn profile URL or slug for /public/phone-number."""
    s = (li_url or "").strip()
    if not s:
        return ""
    if s.startswith("ACw") or s.startswith("ACo"):
        return s
    if "linkedin.com/" in s:
        # Remove query params/fragments for clean /in/<slug> URLs unless sales/lead
        if "/sales/lead/" in s:
            return s.split("?")[0].strip()
        m = re.search(r"(https?://[^/]*linkedin\.com/in/[^/?#\s]+)", s, re.I)
        if m:
            return m.group(1).rstrip("/")
    return s


def split_first_last_name(full_name: str) -> Tuple[str, str]:
    s = re.sub(r"\([^)]*\)", " ", full_name or "")
    s = re.sub(r"[,|·]+.*$", "", s).strip()
    parts = [p for p in s.split() if p]
    if not parts:
        return ("", "")
    if len(parts) == 1:
        return (parts[0], "")
    return (parts[0], " ".join(parts[1:]))


class WizLeadsClient:
    """Programmatic wrapper around WizLeads REST API v1.7.0."""

    def __init__(self, api_key: Optional[str] = None, timeout: int = 45):
        self.api_key = (api_key or os.environ.get("WIZLEADS_API_KEY", "")).strip()
        self.timeout = timeout

    def _headers(self, key_override: Optional[str] = None) -> Dict[str, str]:
        k = (key_override or self.api_key or "").strip()
        return {
            "x-api-key": k,
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        json_body: Optional[Dict[str, Any]] = None,
        key_override: Optional[str] = None,
        retries: int = 2,
        timeout: Optional[int] = None,
    ) -> requests.Response:
        k = (key_override or self.api_key or "").strip()
        if not k:
            raise WizLeadsCreditError("WizLeads API key is missing or unconfigured.", status_code=401)

        url = f"{WIZLEADS_BASE_URL}{path}"
        req_timeout = timeout or self.timeout

        for attempt in range(retries + 1):
            _RATE_LIMITER.wait()
            try:
                resp = requests.request(
                    method=method,
                    url=url,
                    headers=self._headers(k),
                    params=params,
                    json=json_body,
                    timeout=req_timeout,
                )
            except requests.RequestException as e:
                if attempt < retries:
                    time.sleep(1.5 * (attempt + 1))
                    continue
                raise RuntimeError(f"WizLeads network error: {e}")

            if resp.status_code == 401:
                detail = self._extract_detail(resp) or "Invalid or expired WizLeads API key."
                raise WizLeadsCreditError(f"WizLeads authentication failed (401): {detail}", status_code=401)
            if resp.status_code == 402:
                detail = self._extract_detail(resp) or "Insufficient WizLeads credits."
                raise WizLeadsCreditError(f"WizLeads out of credits (402): {detail}", status_code=402)
            if resp.status_code == 403:
                detail = self._extract_detail(resp) or "WizLeads plan ineligible for this endpoint."
                raise WizLeadsCreditError(f"WizLeads plan error (403): {detail}", status_code=403)
            if resp.status_code == 429:
                if attempt < retries:
                    time.sleep(2.5 * (attempt + 1))
                    continue
                raise RuntimeError("WizLeads rate limit exceeded (429). Please retry shortly.")
            return resp

        raise RuntimeError("WizLeads request failed after retries.")

    @staticmethod
    def _extract_detail(resp: requests.Response) -> str:
        try:
            data = resp.json()
            if isinstance(data, dict):
                return str(data.get("detail") or data.get("message") or data.get("error") or "")
        except Exception:
            pass
        return (resp.text or "")[:200].strip()

    # ------------------------------------------------------------------
    # Usage & Account Health
    # ------------------------------------------------------------------
    def check_usage(self) -> Dict[str, Any]:
        """Checks /ai/search/usage to verify API key validity and daily free AI searches."""
        resp = self._request("GET", "/ai/search/usage")
        if resp.status_code != 200:
            raise RuntimeError(self._extract_detail(resp) or f"HTTP {resp.status_code}")
        return resp.json()

    # ------------------------------------------------------------------
    # Email & Phone Enrichment (Integrates with LeadOcean in ContactFinder)
    # ------------------------------------------------------------------
    def find_work_email(
        self,
        first_name: str,
        last_name: str = "",
        website: str = "",
        max_pending_retries: int = 3,
    ) -> Dict[str, Any]:
        """Calls GET /email/find-email. Handles 409/504 pending lookups gracefully."""
        fname = (first_name or "").strip()
        lname = (last_name or "").strip()
        if fname and not lname and " " in fname:
            fname, lname = split_first_last_name(fname)
        domain = clean_domain_or_website(website)
        if not fname or not domain:
            return {"email": None, "error": "Missing name or domain"}

        params: Dict[str, str] = {"first_name": fname, "website": domain}
        if lname:
            params["last_name"] = lname

        for pending_try in range(max_pending_retries + 1):
            resp = self._request("GET", "/email/find-email", params=params, timeout=50)
            if resp.status_code in (409, 504):
                if pending_try < max_pending_retries:
                    time.sleep(8)
                    continue
                return {"email": None, "error": f"Lookup pending timeout ({resp.status_code})"}
            if resp.status_code == 200:
                return resp.json()
            if resp.status_code == 400:
                return {"email": None, "error": self._extract_detail(resp) or "Invalid input"}
            return {"email": None, "error": self._extract_detail(resp) or f"HTTP {resp.status_code}"}
        return {"email": None, "error": "Pending lookup timed out"}

    def find_personal_email(self, li_url: str) -> Dict[str, Any]:
        """Calls GET /email/find-personal-email (requires ACwAA or ACoAA URN)."""
        urn = extract_linkedin_urn(li_url)
        if not urn:
            return {"email": None, "error": "Requires LinkedIn URN (ACw.../ACo...)"}
        resp = self._request("GET", "/email/find-personal-email", params={"li_url": urn})
        if resp.status_code == 200:
            data = resp.json()
            if isinstance(data, list) and data:
                return data[0]
            if isinstance(data, dict):
                return data
        return {"email": None, "error": self._extract_detail(resp) or f"HTTP {resp.status_code}"}

    def verify_email(self, email: str, max_pending_retries: int = 2) -> Dict[str, Any]:
        clean = (email or "").strip()
        if not clean or "@" not in clean:
            return {"email": clean, "status": "invalid"}
        for pending_try in range(max_pending_retries + 1):
            resp = self._request("GET", "/email/verify-email", params={"email": clean})
            if resp.status_code in (409, 504) and pending_try < max_pending_retries:
                time.sleep(6)
                continue
            if resp.status_code == 200:
                return resp.json()
            return {"email": clean, "status": "error", "error": self._extract_detail(resp)}
        return {"email": clean, "status": "unknown"}

    def find_phone(self, li_url: str) -> Dict[str, Any]:
        """Calls GET /public/phone-number (works with /in/<slug>, /in/<URN>, or /sales/lead/<URN>)."""
        clean_li = normalize_linkedin_profile_input(li_url)
        if not clean_li:
            return {"phone": None, "error": "Missing LinkedIn profile URL"}
        resp = self._request("GET", "/public/phone-number", params={"li_url": clean_li}, timeout=45)
        if resp.status_code == 200:
            return resp.json()
        if resp.status_code in (400, 422, 503):
            return {"phone": None, "error": self._extract_detail(resp) or f"HTTP {resp.status_code}"}
        return {"phone": None, "error": self._extract_detail(resp) or f"HTTP {resp.status_code}"}

    def enrich_person_contact(
        self,
        name: str = "",
        website: str = "",
        linkedin_url: str = "",
        want_email: bool = True,
        want_phone: bool = True,
    ) -> Dict[str, Any]:
        """
        Combined contact enrichment via WizLeads:
        - Finds work email (GET /email/find-email)
        - Falls back to personal email (GET /email/find-personal-email) if URN available
        - Finds mobile phone (GET /public/phone-number) using LinkedIn profile URL
        - If LinkedIn URN is present and details still missing, checks /public/enrich/profile
        """
        email = ""
        phone = ""
        email_provider = ""
        catchall = ""
        notes: List[str] = []

        if want_email and name and website:
            fname, lname = split_first_last_name(name)
            res = self.find_work_email(fname, lname, website)
            if res.get("email"):
                email = str(res["email"]).strip()
                email_provider = str(res.get("provider") or "")
                catchall = str(res.get("catchall") or "")
                notes.append(f"Work email via WizLeads ({email_provider or 'verified'})")
            elif res.get("error"):
                notes.append(f"Work email: {res['error']}")

        if want_email and not email and linkedin_url:
            urn = extract_linkedin_urn(linkedin_url)
            if urn:
                pres = self.find_personal_email(urn)
                if pres.get("email"):
                    email = str(pres["email"]).strip()
                    notes.append("Personal email via WizLeads")

        if want_phone and linkedin_url:
            ph = self.find_phone(linkedin_url)
            if ph.get("phone"):
                phone = str(ph["phone"]).strip()
                notes.append("Phone via WizLeads")
            elif ph.get("error"):
                notes.append(f"Phone: {ph['error']}")

        # If URN is available and still missing either email or phone, check public profile enrichment
        urn = extract_linkedin_urn(linkedin_url)
        if urn and ((want_email and not email) or (want_phone and not phone)):
            try:
                profs = self.enrich_profile([urn])
                if profs:
                    p0 = profs[0]
                    if want_email and not email and p0.get("emailPersonal"):
                        email = str(p0["emailPersonal"]).strip()
                        notes.append("Profile email via WizLeads")
                    if want_phone and not phone and p0.get("phoneNumbers"):
                        phone = str(p0["phoneNumbers"]).split(",")[0].strip()
                        notes.append("Profile phone via WizLeads")
            except WizLeadsCreditError:
                raise
            except Exception:
                pass

        return {
            "email": email,
            "phone": phone,
            "provider": email_provider,
            "catchall": catchall,
            "notes": "; ".join(notes),
        }

    # ------------------------------------------------------------------
    # Profile & Company Enrichment
    # ------------------------------------------------------------------
    def enrich_profile(self, urns: List[str]) -> List[Dict[str, Any]]:
        clean = [u.strip() for u in urns if u and u.strip()][:25]
        if not clean:
            return []
        resp = self._request("GET", "/public/enrich/profile", params={"urns": ",".join(clean)})
        if resp.status_code == 200 and isinstance(resp.json(), list):
            return resp.json()
        return []

    def get_company_linkedin_id(self, company_url_or_slug: str) -> Dict[str, Any]:
        c = (company_url_or_slug or "").strip()
        if not c:
            return {}
        resp = self._request("GET", "/public/company-linkedin-id", params={"company": c})
        if resp.status_code == 200:
            return resp.json()
        return {}

    def enrich_company(self, companies: List[str]) -> List[Dict[str, Any]]:
        """
        Calls GET /public/enrich/company?companies=...
        Accepts company IDs, usernames, or LinkedIn company page URLs (up to 25).
        """
        clean = [c.strip() for c in companies if c and c.strip()][:25]
        if not clean:
            return []
        resp = self._request("GET", "/public/enrich/company", params={"companies": ",".join(clean)})
        if resp.status_code == 200 and isinstance(resp.json(), list):
            return resp.json()
        return []

    # ------------------------------------------------------------------
    # AI Search (Profile Search & Company Search)
    # ------------------------------------------------------------------
    def ai_search(
        self,
        prompt: str,
        title: Optional[str] = None,
        run_name: Optional[str] = None,
        max_wait: int = 90,
        stop_event: Optional[threading.Event] = None,
    ) -> Dict[str, Any]:
        """
        Starts a WizLeads AI search (POST /ai/search), auto-answers clarification prompts
        with defaults if 'Needs Input', and polls until Completed/Failed or timeout.
        Returns the full SearchView dict.
        """
        body: Dict[str, Any] = {"prompt": prompt[:9900]}
        if title:
            body["title"] = title[:60]
        if run_name:
            body["name"] = run_name[:60]

        resp = self._request("POST", "/ai/search", json_body=body, timeout=45)
        if resp.status_code != 200:
            raise RuntimeError(f"WizLeads AI Search failed ({resp.status_code}): {self._extract_detail(resp)}")

        view = resp.json()
        job_id = view.get("job_id")
        if not job_id:
            return view

        deadline = time.time() + max_wait
        replied_needs_input = False

        while time.time() < deadline:
            if stop_event and stop_event.is_set():
                return view

            status = view.get("status", "")
            is_final = bool(view.get("final", False))

            if status == "Needs Input" and not replied_needs_input:
                replied_needs_input = True
                try:
                    rep = self._request(
                        "POST",
                        f"/ai/search/{job_id}/reply",
                        json_body={"answers": {}},
                        timeout=45,
                    )
                    if rep.status_code == 200:
                        view = rep.json()
                        continue
                except WizLeadsCreditError:
                    raise
                except Exception as e:
                    logger.warning(f"AI search Needs Input reply warning: {e}")

            if status in ("Completed", "Failed") and is_final:
                return view

            # Also break early if results already landed even if suggestions are still finalizing
            if status == "Completed" and view.get("results"):
                return view

            time.sleep(2.5)
            poll = self._request("GET", f"/ai/search/{job_id}", timeout=30)
            if poll.status_code == 200:
                view = poll.json()

        return view

    # ------------------------------------------------------------------
    # Scraping Tasks & CSV Download
    # ------------------------------------------------------------------
    def create_task_from_ai_search(
        self,
        job_id: str,
        run: int = 1,
        name: Optional[str] = None,
        preview: bool = False,
        enrich_emails: bool = False,
        enrich_phones: bool = False,
    ) -> str:
        payload: Dict[str, Any] = {
            "run": int(run),
            "preview": bool(preview),
            "enrich_emails": bool(enrich_emails),
            "enrich_phones": bool(enrich_phones),
        }
        if name:
            payload["name"] = name
        resp = self._request("POST", f"/ai/search/{job_id}/task", json_body=payload, timeout=45)
        if resp.status_code != 200:
            raise RuntimeError(f"WizLeads create task error ({resp.status_code}): {self._extract_detail(resp)}")
        return str(resp.json().get("task_id", ""))

    def create_salesnav_task(
        self,
        links: List[str],
        task_type: str = "salesnav-profile",
        name: str = "AutoScrapper Task",
        enrich_emails: bool = False,
        enrich_phones: bool = False,
        split_searches: bool = True,
        end_page: Optional[int] = None,
    ) -> str:
        """Calls POST /tasks/add with account-less Sales Navigator links."""
        formatted_links = [{"link": u.strip(), "end_page": end_page} for u in links if u and u.strip()]
        payload = {
            "name": name,
            "type": task_type,
            "account": "salesnav",
            "inputs": {
                "accounts": None,
                "links": formatted_links,
                "useAccountless": True,
                "splitSearches": bool(split_searches) and len(formatted_links) <= 5,
                "enrichEmails": bool(enrich_emails) if task_type == "salesnav-profile" else False,
                "enrichPhones": bool(enrich_phones) if task_type == "salesnav-profile" else False,
            },
        }
        resp = self._request("POST", "/tasks/add", json_body=payload, timeout=45)
        if resp.status_code != 200:
            raise RuntimeError(f"WizLeads /tasks/add failed ({resp.status_code}): {self._extract_detail(resp)}")
        return str(resp.json().get("task_id", ""))

    def get_task(self, task_id: str) -> Dict[str, Any]:
        resp = self._request("GET", f"/tasks/{task_id}", timeout=30)
        if resp.status_code != 200:
            raise RuntimeError(f"WizLeads task detail error ({resp.status_code}): {self._extract_detail(resp)}")
        return resp.json()

    def abort_task(self, task_id: str) -> None:
        try:
            self._request("POST", "/tasks/abort", json_body={"task_id": task_id}, timeout=20)
        except Exception:
            pass

    def poll_and_download_task(
        self,
        task_id: str,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        stop_event: Optional[threading.Event] = None,
        max_wait: int = 360,
    ) -> List[Dict[str, Any]]:
        deadline = time.time() + max_wait
        while time.time() < deadline:
            if stop_event and stop_event.is_set():
                self.abort_task(task_id)
                time.sleep(2)
                detail = self.get_task(task_id)
                if detail.get("link"):
                    return self._download_task_results(detail["link"])
                return []

            detail = self.get_task(task_id)
            if on_progress:
                on_progress(detail)

            status = detail.get("status", "")
            if status in ("Done", "Failed", "Aborted"):
                if detail.get("errmsg") == "NO_CREDITS":
                    raise WizLeadsCreditError("WizLeads task stopped: NO_CREDITS", status_code=402)
                if detail.get("link"):
                    return self._download_task_results(detail["link"])
                if status == "Failed":
                    raise RuntimeError(f"WizLeads task failed: {detail.get('errmsg') or 'Unknown error'}")
                return []

            time.sleep(8)

        # Timeout reached; fetch whatever link exists if any
        detail = self.get_task(task_id)
        if detail.get("link"):
            return self._download_task_results(detail["link"])
        return []

    def _download_task_results(self, download_url: str) -> List[Dict[str, Any]]:
        r = requests.get(download_url, timeout=60)
        if r.status_code != 200:
            return []
        text = r.content.decode("utf-8-sig", errors="replace")
        stripped = text.lstrip()
        if stripped.startswith("[") or stripped.startswith("{"):
            try:
                parsed = r.json()
                return parsed if isinstance(parsed, list) else [parsed]
            except Exception:
                pass
        reader = csv.DictReader(io.StringIO(text))
        return [dict(row) for row in reader]

    def preview_salesnav_search(
        self,
        link: str,
        search_type: str = "salesnav-profile",
        end_page: int = 1,
    ) -> Dict[str, Any]:
        path = (
            "/public/enrich/company/search_preview"
            if search_type == "salesnav-company"
            else "/public/enrich/profile/search_preview"
        )
        resp = self._request("GET", path, params={"link": link, "end_page": end_page, "preview": "long"})
        if resp.status_code != 200:
            raise RuntimeError(f"WizLeads search preview failed ({resp.status_code}): {self._extract_detail(resp)}")
        return resp.json()


def _pick(row: Dict[str, Any], keys: List[str], default: str = "") -> str:
    lower_map = {str(k).strip().lower(): v for k, v in row.items()}
    for k in keys:
        val = row.get(k) if k in row else lower_map.get(k.lower())
        if val not in (None, "") and not isinstance(val, (dict, list)):
            return str(val).strip()
    return default


def normalize_wizleads_profile_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Maps a WizLeads profile preview/CSV/API row into standardized lead dictionary fields."""
    fname = _pick(row, ["firstName", "first_name", "First Name", "fname"])
    lname = _pick(row, ["lastName", "last_name", "Last Name", "lname"])
    full_name = _pick(row, ["fullName", "full_name", "Full Name", "Full name", "name", "Name"])
    if not full_name and (fname or lname):
        full_name = f"{fname} {lname}".strip()

    title = _pick(row, ["title", "Title", "jobTitle", "job_title", "Job Title", "position", "currentPosition", "headline"])
    company = _pick(row, ["companyName", "company_name", "Company Name", "company", "Company", "organization", "currentCompany"])
    if not company and isinstance(row.get("positions"), list) and row["positions"]:
        pos0 = row["positions"][0] or {}
        if isinstance(pos0.get("company"), dict):
            company = str(pos0["company"].get("name") or "").strip()
        if not title and pos0.get("title"):
            title = str(pos0.get("title")).strip()

    li_url = _pick(row, [
        "url", "linkedinUrl", "linkedin_url", "LinkedIn URL", "Linkedin URL",
        "profileUrl", "profile_url", "Profile URL", "linkedin", "LinkedIn",
        "publicUrl", "public_url", "sales_url", "salesNavigatorUrl", "salesNavUrl", "urn",
    ])
    if li_url and (li_url.startswith("ACw") or li_url.startswith("ACo")) and "http" not in li_url:
        li_url = f"https://www.linkedin.com/in/{li_url}"

    company_li = _pick(row, [
        "companyUrl", "company_url", "Company LinkedIn URL", "companyLinkedinUrl",
        "company_linkedin_url", "companyLinkedIn", "company_page",
    ])
    website = _pick(row, ["website", "Website", "companyWebsite", "company_website", "Company website", "domain", "companyDomain"])
    industry = _pick(row, ["industry", "Industry", "companyIndustry"])
    company_size = _pick(row, ["companySize", "company_size", "Company size", "headcount", "employee_count", "employees", "size"])
    location = _pick(row, ["location", "Location", "geoLocation", "country", "city", "region"])
    email = _pick(row, ["email", "Email", "workEmail", "work_email", "enriched_email", "emailPersonal"])
    phone = _pick(row, ["phone", "Phone", "mobile", "phoneNumber", "phone_number", "enriched_phone", "phoneNumbers"])

    return {
        "Full name": full_name,
        "Title": title,
        "Company name": company,
        "Company website": website,
        "Company LinkedIn URL": company_li,
        "Industry": industry,
        "Company size": company_size,
        "Location": location,
        "Profile URL": li_url,
        "Email": email,
        "Phone": phone,
        "Decision maker name": full_name,
        "Decision maker title": title,
        "Decision maker LinkedIn URL": li_url,
        "Company data source": "WizLeads API",
        "Contact type": "WizLeads",
    }


def normalize_wizleads_company_row(row: Dict[str, Any]) -> Dict[str, Any]:
    """Maps a WizLeads company preview/CSV/API row into standardized company dictionary fields."""
    name = _pick(row, ["name", "Name", "companyName", "company_name", "Company Name", "company", "Company"])
    website = _pick(row, ["website", "Website", "companyWebsite", "company_website", "domain", "url_website"])
    if website and not website.startswith("http") and "." in website:
        website = f"https://{website}"
    domain = clean_domain_or_website(website)
    li_page = _pick(row, ["page", "linkedinUrl", "linkedin_url", "companyLinkedinUrl", "Company LinkedIn URL", "sales_navigator_page", "url"])
    if not li_page and row.get("id"):
        li_page = f"https://www.linkedin.com/company/{row['id']}/"
    industry = _pick(row, ["industry", "Industry"])
    emp_count = _pick(row, ["employee_count", "employeeCount", "employees", "headcount", "companySize", "company_size", "Company size", "size"])
    hq = row.get("headquarters")
    hq_str = ""
    if isinstance(hq, dict):
        parts = [hq.get("city"), hq.get("geoarea"), hq.get("country")]
        hq_str = ", ".join([str(p).strip() for p in parts if p])
    location = _pick(row, ["location", "Location"]) or hq_str or _pick(row, ["headquarters", "Headquarters"])
    description = _pick(row, ["description", "Description", "about"])
    specialties = row.get("specialties")
    if isinstance(specialties, list):
        specialties = ", ".join(str(s) for s in specialties if s)

    return {
        "Company name": name,
        "Company website": website,
        "Domain": domain,
        "Company LinkedIn URL": li_page,
        "Industry": industry,
        "Company size": emp_count,
        "Headquarters": location,
        "Description": description,
        "Specialties": str(specialties or ""),
        "Year Founded": _pick(row, ["year_founded", "yearFounded", "founded"]),
        "Company Type": _pick(row, ["type", "companyType"]),
        "Company data source": "WizLeads API",
    }
