"""
FastAPI Backend API Server for AI Auto Scrapper
Executes the precision-first SerpAPI decision-maker LinkedIn URL finder algorithm.
"""
from __future__ import annotations

import io
import json
import logging
import os
import re
import sys
import tempfile
import threading
import time
import traceback
import unittest
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("server")

# Path setup
BASE_DIR = Path(__file__).resolve().parent
ROOT_DIR = BASE_DIR.parent
sys.path.insert(0, str(BASE_DIR))

# Load .env
from dotenv import load_dotenv
load_dotenv(ROOT_DIR / ".env", override=True)
load_dotenv(BASE_DIR / ".env", override=True)

from fastapi import FastAPI, File, Form, HTTPException, UploadFile, Header, Depends
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel
import database

import pandas as pd
from linkedin_finder import (
    Config,
    LinkedInFinder,
    Lookup,
    SerpApiClient,
    process_file,
    write_excel,
    RowResult,
    FatalSerpError,
)
from linkedin_collector import CollectorConfig, KeywordLinkedInCollector, clean_linkedin_url, CollectorCreditError
from social_media_scraper import SocialMediaScraper
from decision_maker_finder import DecisionMakerFinder, CreditLimitError
from leadocean_enricher import LeadOceanEnricher, load_config as load_leadocean_config
from gemini_lead_auditor import audit_leads_with_gemini, get_gemini_api_key, call_gemini_api, GeminiCreditError
from wizleads_client import (
    WizLeadsClient,
    WizLeadsCreditError,
    clean_domain_or_website,
    normalize_wizleads_profile_row,
    normalize_wizleads_company_row,
    split_first_last_name,
)

app = FastAPI(title="AI Auto Scrapper API", version="1.0.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "https://ai-auto-scrapper.vercel.app",
    ],
    allow_origin_regex=r"^https:\/\/.*\.vercel\.app$",
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

TEMP_STORAGE: Dict[str, Path] = {}
COLLECTOR_TASKS: Dict[str, Dict[str, Any]] = {}
SOCIAL_TASKS: Dict[str, Dict[str, Any]] = {}


class EnrichRowsPayload(BaseModel):
    records: List[Dict[str, Any]]
    config: Optional[Dict[str, Any]] = None
    serpapiKey: Optional[str] = None
    serpApiKey: Optional[str] = None
    wizleadsApiKey: Optional[str] = None
    wizleadsKey: Optional[str] = None
    engine: Optional[str] = "serpapi"  # "serpapi" | "wizleads" | "waterfall"
    apiKey: Optional[str] = None


class SocialEnrichPayload(BaseModel):
    records: List[Dict[str, Any]]
    mode: Optional[str] = "website"
    batchSize: Optional[int] = 5
    delay: Optional[float] = 1.0


class SocialStartPayload(BaseModel):
    records: Optional[List[Dict[str, Any]]] = None
    websites: Optional[List[str]] = None
    mode: Optional[str] = "website"
    batchSize: Optional[int] = 5
    delay: Optional[float] = 1.0


class DecisionMakerPayload(BaseModel):
    records: List[Dict[str, Any]]
    serpapiKey: Optional[str] = None
    serpApiKey: Optional[str] = None
    serperKey: Optional[str] = None
    serperApiKey: Optional[str] = None
    wizleadsApiKey: Optional[str] = None
    wizleadsKey: Optional[str] = None
    apiKey: Optional[str] = None
    engine: Optional[str] = "serpapi"  # "serpapi" | "serper" | "wizleads" | "waterfall"
    maxQueries: Optional[int] = 2
    delay: Optional[float] = 0.5


class UpdateDecisionMakerConfigPayload(BaseModel):
    serpapiKey: Optional[str] = None
    serpApiKey: Optional[str] = None
    serperKey: Optional[str] = None
    serperApiKey: Optional[str] = None
    wizleadsApiKey: Optional[str] = None
    wizleadsKey: Optional[str] = None
    defaultEngine: Optional[str] = None


class ContactEnrichPayload(BaseModel):
    records: List[Dict[str, Any]]
    apiKey: Optional[str] = None
    wizleadsApiKey: Optional[str] = None
    wizleadsKey: Optional[str] = None
    provider: Optional[str] = "waterfall"  # "waterfall" | "wizleads" | "leadocean"
    delay: Optional[float] = 0.3
    overwrite: Optional[bool] = False


class UpdateLeadOceanConfigPayload(BaseModel):
    apiKey: Optional[str] = None
    url: Optional[str] = None
    authName: Optional[str] = None


class UpdateWizLeadsConfigPayload(BaseModel):
    apiKey: Optional[str] = None


class LoginPayload(BaseModel):
    email: str
    password: str


class UserKeyUpdatePayload(BaseModel):
    serpapiKey: Optional[str] = None
    serpApiKey: Optional[str] = None
    serpapi_key: Optional[str] = None
    serperKey: Optional[str] = None
    serperApiKey: Optional[str] = None
    serper_key: Optional[str] = None
    serper_api_key: Optional[str] = None
    geminiApiKey: Optional[str] = None
    gemini_api_key: Optional[str] = None
    leadoceanApiKey: Optional[str] = None
    leadocean_api_key: Optional[str] = None
    wizleadsApiKey: Optional[str] = None
    wizleads_api_key: Optional[str] = None
    wizleadsKey: Optional[str] = None
    apiKey: Optional[str] = None
    leadoceanEndpoint: Optional[str] = None
    leadocean_endpoint: Optional[str] = None
    url: Optional[str] = None
    apifyToken: Optional[str] = None
    apify_token: Optional[str] = None
    openaiApiKey: Optional[str] = None
    openai_api_key: Optional[str] = None
    defaultEngine: Optional[str] = None
    default_engine: Optional[str] = None
    defaultDecisionMakerEngine: Optional[str] = None


class ChatMessageItem(BaseModel):
    role: str
    content: str


class AssistantChatPayload(BaseModel):
    message: str
    history: Optional[List[ChatMessageItem]] = None
    geminiApiKey: Optional[str] = None


class AdminCreateUserPayload(BaseModel):
    email: str
    password: str
    name: Optional[str] = ""
    role: Optional[str] = "user"


class AdminChangePasswordPayload(BaseModel):
    email: str
    password: str


class AdminDeleteUserPayload(BaseModel):
    email: str


class AdminUpdateUserPayload(BaseModel):
    email: str
    name: Optional[str] = None
    role: Optional[str] = None
    password: Optional[str] = None


class AdminSyncUserItem(BaseModel):
    email: str
    password: Optional[str] = None
    name: Optional[str] = ""
    role: Optional[str] = "user"


class AdminSyncUsersPayload(BaseModel):
    users: List[AdminSyncUserItem]


class ProjectPayload(BaseModel):
    id: Optional[str] = None
    name: str
    description: Optional[str] = ""
    moduleType: Optional[str] = "decision-maker"
    records: Optional[List[Dict[str, Any]]] = []
    config: Optional[Dict[str, Any]] = {}
    status: Optional[str] = "completed"
    sourceFileName: Optional[str] = ""
    createdAt: Optional[str] = None
    updatedAt: Optional[str] = None
    totalRecords: Optional[int] = None
    enrichedRecords: Optional[int] = None


def get_current_user_optional(authorization: Optional[str] = Header(None)) -> Optional[Dict[str, Any]]:
    """Resolves authenticated user from Bearer token if present."""
    if not authorization:
        return None
    token = authorization.replace("Bearer ", "").strip()
    return database.get_user_by_token(token)


def get_current_user(authorization: Optional[str] = Header(None)) -> Dict[str, Any]:
    """Requires valid Bearer token. Raises HTTP 401 otherwise."""
    user = get_current_user_optional(authorization)
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required. Please log in.")
    return user


def get_effective_user_key(user: Optional[Dict[str, Any]], key_name: str, fallback_env: str = "") -> str:
    """
    Returns the user's isolated configured API key from database.
    If the user has not configured the key, falls back to server environment variable.
    """
    if user:
        user_keys = database.get_user_keys(user["id"])
        val = user_keys.get(key_name, "")
        if val and str(val).strip():
            return str(val).strip()
    if fallback_env:
        return os.environ.get(fallback_env, "").strip()
    return ""


@app.post("/api/auth/login")
def auth_login(payload: LoginPayload):
    """Logs in user with email and password, returning session token & user keys."""
    user = database.authenticate_user(payload.email, payload.password)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid email or password.")

    token = database.create_session(user["id"], days_valid=30)
    keys = database.get_user_keys(user["id"])

    return {
        "status": "ok",
        "token": token,
        "user": user,
        "keys": keys,
    }


@app.get("/api/auth/me")
def auth_me(authorization: Optional[str] = Header(None)):
    """Validates session and returns current authenticated user and their configured keys."""
    user = get_current_user(authorization)
    keys = database.get_user_keys(user["id"])
    return {
        "status": "ok",
        "user": user,
        "keys": keys,
    }


@app.post("/api/auth/logout")
def auth_logout(authorization: Optional[str] = Header(None)):
    """Logs out user by invalidating their active session token."""
    if authorization:
        database.delete_session(authorization)
    return {"status": "ok", "message": "Logged out successfully."}


@app.get("/api/user/keys")
def get_user_keys_endpoint(authorization: Optional[str] = Header(None)):
    """Returns the isolated API keys configured specifically for the logged-in user."""
    user = get_current_user(authorization)
    keys = database.get_user_keys(user["id"])
    return {"status": "ok", "keys": keys}


@app.post("/api/user/keys")
def update_user_keys_endpoint(payload: UserKeyUpdatePayload, authorization: Optional[str] = Header(None)):
    """Updates API keys for the logged-in user in their private database record and active process environment."""
    user = get_current_user_optional(authorization)
    updated = {}
    if user:
        updated = database.update_user_keys(user["id"], payload.model_dump(exclude_unset=True))

    # Synchronize newly saved keys into runtime environment so all active modules pick them up immediately
    s_key = (payload.serpapiKey or payload.serpApiKey or payload.serpapi_key or "").strip()
    if s_key:
        os.environ["SERPAPI_KEY"] = s_key
    sr_key = (payload.serperKey or payload.serperApiKey or payload.serper_key or payload.serper_api_key or "").strip()
    if sr_key:
        os.environ["SERPER_API_KEY"] = sr_key
    g_key = (payload.geminiApiKey or payload.gemini_api_key or "").strip()
    if g_key:
        os.environ["GEMINI_API_KEY"] = g_key
    lo_key = (payload.leadoceanApiKey or payload.leadocean_api_key or payload.apiKey or "").strip()
    if lo_key:
        os.environ["LEADOCEAN_API_KEY"] = lo_key
    wl_key = (payload.wizleadsApiKey or payload.wizleads_api_key or payload.wizleadsKey or "").strip()
    if wl_key:
        os.environ["WIZLEADS_API_KEY"] = wl_key
    ap_key = (payload.apifyToken or payload.apify_token or "").strip()
    if ap_key:
        os.environ["APIFY_TOKEN"] = ap_key

    msg = f"API keys updated successfully for {user['email']}." if user else "API keys updated successfully in server environment."
    return {
        "status": "ok",
        "message": msg,
        "keys": updated,
    }


def require_admin(user: Dict[str, Any]) -> None:
    """
    Restricts access to user and team management exclusively to administrators.
    Allows users with role='admin' or Puja (puja@gmail.com).
    Raises HTTP 403 Forbidden for regular users.
    """
    if not user:
        raise HTTPException(status_code=401, detail="Authentication required.")
    role = (user.get("role") or "").strip().lower()
    email = (user.get("email") or "").strip().lower()
    if role != "admin" and email != "puja@gmail.com":
        raise HTTPException(
            status_code=403,
            detail="Access denied. Administrator privileges are required to view or manage user accounts."
        )


@app.get("/api/admin/users")
def admin_list_users(authorization: Optional[str] = Header(None)):
    """Lists all users for team management - restricted to administrators."""
    user = get_current_user(authorization)
    require_admin(user)
    return {"status": "ok", "users": database.list_users()}


@app.post("/api/admin/users/create")
def admin_create_user(payload: AdminCreateUserPayload, authorization: Optional[str] = Header(None)):
    """Creates a new user directly from the web interface - restricted to administrators."""
    user = get_current_user(authorization)
    require_admin(user)
    clean_email = payload.email.strip().lower()
    try:
        new_user = database.create_user(
            email=clean_email,
            password=payload.password,
            name=payload.name or "",
            role=payload.role or "user"
        )
        return {"status": "ok", "user": new_user}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        if "UNIQUE constraint failed" in str(e):
            raise HTTPException(
                status_code=400,
                detail=f"User with email '{clean_email}' already exists in the database. Duplicate email IDs are not allowed."
            )
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/admin/users/update")
def admin_update_user(payload: AdminUpdateUserPayload, authorization: Optional[str] = Header(None)):
    """Updates user details (name, role, password) - restricted to administrators."""
    user = get_current_user(authorization)
    require_admin(user)
    clean_email = payload.email.strip().lower()
    if clean_email == "puja@gmail.com" and payload.role and payload.role != "admin":
        raise HTTPException(status_code=400, detail="Cannot revoke admin privileges from the primary admin account Puja.")
    try:
        ok = database.update_user(
            email=clean_email,
            name=payload.name,
            role=payload.role,
            new_password=payload.password
        )
        if not ok:
            raise HTTPException(status_code=404, detail="User not found.")
        return {"status": "ok", "message": f"User {clean_email} updated successfully."}
    except ValueError as ve:
        raise HTTPException(status_code=400, detail=str(ve))
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/admin/users/change-password")
def admin_change_password(payload: AdminChangePasswordPayload, authorization: Optional[str] = Header(None)):
    """Updates password for a user - restricted to administrators."""
    user = get_current_user(authorization)
    require_admin(user)
    try:
        ok = database.update_user_password(payload.email, payload.password)
        if not ok:
            raise HTTPException(status_code=404, detail="User not found.")
        return {"status": "ok", "message": f"Password for {payload.email} updated successfully."}
    except Exception as e:
        raise HTTPException(status_code=400, detail=str(e))


@app.post("/api/admin/users/delete")
def admin_delete_user(payload: AdminDeleteUserPayload, authorization: Optional[str] = Header(None)):
    """Deletes a user account - restricted to administrators."""
    user = get_current_user(authorization)
    require_admin(user)
    clean_email = payload.email.strip().lower()
    if user["email"].lower() == clean_email:
        raise HTTPException(status_code=400, detail="Cannot delete your own active account.")
    if clean_email == "puja@gmail.com":
        raise HTTPException(status_code=400, detail="Cannot delete the primary admin account Puja.")
    ok = database.delete_user(clean_email)
    if not ok:
        raise HTTPException(status_code=404, detail="User not found.")
    return {"status": "ok", "message": f"User {clean_email} deleted successfully."}


@app.post("/api/admin/users/sync")
def admin_sync_users(payload: AdminSyncUsersPayload, authorization: Optional[str] = Header(None)):
    """Restores/syncs team members from verified admin state into persistent database."""
    user = get_current_user(authorization)
    require_admin(user)
    synced = []
    for u in payload.users:
        clean_email = u.email.strip().lower()
        if clean_email and "@" in clean_email:
            res = database.sync_user_account(
                email=clean_email,
                password=u.password,
                name=u.name or "",
                role=u.role or "user"
            )
            synced.append(res)
    return {"status": "ok", "synced": synced, "users": database.list_users()}


@app.get("/api/projects")
def get_projects_endpoint(authorization: Optional[str] = Header(None)):
    """Returns all saved projects for the authenticated user, restoring work history across logins."""
    user = get_current_user(authorization)
    projects = database.get_user_projects(user["id"])
    return {"status": "ok", "projects": projects}


@app.post("/api/projects")
def save_project_endpoint(payload: ProjectPayload, authorization: Optional[str] = Header(None)):
    """Saves or updates a project for the authenticated user."""
    user = get_current_user(authorization)
    saved = database.save_user_project(user["id"], payload.model_dump())
    return {"status": "ok", "project": saved}


@app.delete("/api/projects/{project_id}")
def delete_project_endpoint(project_id: str, authorization: Optional[str] = Header(None)):
    """Deletes a project belonging to authenticated user."""
    user = get_current_user(authorization)
    ok = database.delete_user_project(user["id"], project_id)
    if not ok:
        raise HTTPException(status_code=404, detail="Project not found.")
    return {"status": "ok", "message": "Project deleted successfully."}


class SaveHistoryPayload(BaseModel):
    moduleType: str
    searchQuery: str
    records: List[Dict[str, Any]]
    filters: Optional[Dict[str, Any]] = None
    status: Optional[str] = "completed"
    enrichedCount: Optional[int] = None


@app.get("/api/history")
def get_history_list(authorization: Optional[str] = Header(None)):
    """Returns summary list of all search and extraction history for authenticated user."""
    user = get_current_user(authorization)
    items = database.get_user_search_history(user["id"])
    return {"status": "ok", "history": items}


@app.get("/api/history/{history_id}")
def get_history_details(history_id: str, authorization: Optional[str] = Header(None)):
    """Returns full extracted results and records for a specific search history item."""
    user = get_current_user(authorization)
    item = database.get_search_history_by_id(user["id"], history_id)
    if not item:
        raise HTTPException(status_code=404, detail="Search history record not found.")
    return {"status": "ok", "history": item}


@app.post("/api/history")
def save_history_item(payload: SaveHistoryPayload, authorization: Optional[str] = Header(None)):
    """Saves search and extracted records into user's private history archive."""
    user = get_current_user(authorization)
    saved = database.save_search_history(
        user_id=user["id"],
        module_type=payload.moduleType,
        search_query=payload.searchQuery,
        records=payload.records,
        filters=payload.filters,
        status=payload.status or "completed",
        enriched_count=payload.enrichedCount,
    )
    return {"status": "ok", "message": "Search and extracted records saved to history.", "history": saved}


@app.delete("/api/history/{history_id}")
def delete_history_item(history_id: str, authorization: Optional[str] = Header(None)):
    """Deletes a search history record for the user."""
    user = get_current_user(authorization)
    deleted = database.delete_search_history(user["id"], history_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Search history item not found.")
    return {"status": "ok", "message": "History item deleted successfully."}


@app.delete("/api/history")
def clear_all_history(authorization: Optional[str] = Header(None)):
    """Clears all extraction history for the authenticated user only."""
    user = get_current_user(authorization)
    count = database.clear_user_search_history(user["id"])
    return {"status": "ok", "message": f"Cleared {count} history items for {user['email']}."}


@app.get("/api/history/{history_id}/export")
def export_history_file(
    history_id: str,
    format: str = "xlsx",
    token: Optional[str] = None,
    authorization: Optional[str] = Header(None),
):
    """Exports and downloads the extracted records from user history as formatted XLSX or CSV."""
    auth_header = authorization or (f"Bearer {token}" if token else None)
    user = get_current_user(auth_header)
    item = database.get_search_history_by_id(user["id"], history_id)
    if not item:
        raise HTTPException(status_code=404, detail="Search history record not found.")
    records = item.get("records", [])
    if not records:
        raise HTTPException(status_code=400, detail="No records to export.")

    flat_rows = []
    for r in records:
        flat = dict(r)
        custom = flat.pop("customFields", None)
        if isinstance(custom, dict):
            for k, v in custom.items():
                if k not in flat:
                    flat[k] = v
        flat_rows.append(flat)

    df = pd.DataFrame(flat_rows)
    temp_dir = tempfile.mkdtemp()
    clean_title = re.sub(r'[^a-zA-Z0-9_-]', '_', item.get("searchQuery", "leads"))[:40]

    if format.lower() == "csv":
        out_filename = f"{clean_title}_{history_id[:8]}.csv"
        out_path = Path(temp_dir) / out_filename
        df.to_csv(out_path, index=False)
        return FileResponse(out_path, media_type="text/csv", filename=out_filename)
    else:
        out_filename = f"{clean_title}_{history_id[:8]}.xlsx"
        out_path = Path(temp_dir) / out_filename
        with pd.ExcelWriter(out_path, engine="openpyxl") as writer:
            df.to_excel(writer, index=False, sheet_name="Extracted Leads")
        return FileResponse(
            out_path,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            filename=out_filename
        )


@app.get("/api/health")
def health(authorization: Optional[str] = Header(None)):
    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    api_key = user_keys.get("serpapi_key", "").strip() or os.environ.get("SERPAPI_KEY", "").strip()
    is_set = bool(api_key and not api_key.startswith("your_"))
    masked = (api_key[:4] + "..." + api_key[-4:]) if is_set and len(api_key) > 8 else ("configured" if is_set else "missing")

    wl_key = (user_keys.get("wizleads_api_key", "") or os.environ.get("WIZLEADS_API_KEY", "")).strip()
    wl_set = bool(wl_key and not wl_key.startswith("your_"))
    wl_masked = (wl_key[:4] + "..." + wl_key[-4:]) if wl_set and len(wl_key) > 8 else ("configured" if wl_set else "missing")

    return {
        "status": "ok",
        "hasSerpApiKey": is_set,
        "keyPreview": masked,
        "hasWizLeadsKey": wl_set,
        "wizleadsKeyPreview": wl_masked,
        "engine": "SerpAPI & WizLeads Decision Maker LinkedIn URL Finder",
        "user": user["email"] if user else None,
    }


@app.get("/api/wizleads/config")
def get_wizleads_config(authorization: Optional[str] = Header(None)):
    """Returns current WizLeads configuration & optional live AI search credit usage check."""
    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    wl_key = (user_keys.get("wizleads_api_key", "") or os.environ.get("WIZLEADS_API_KEY", "")).strip()
    wl_set = bool(wl_key and not wl_key.startswith("your_"))
    wl_masked = (wl_key[:4] + "..." + wl_key[-4:]) if wl_set and len(wl_key) > 8 else ("configured" if wl_set else "missing")

    usage = None
    valid = None
    if wl_set:
        try:
            usage = WizLeadsClient(api_key=wl_key).check_usage()
            valid = True
        except WizLeadsCreditError:
            valid = False
        except Exception:
            pass

    return {
        "status": "ok",
        "hasApiKey": wl_set,
        "keyPreview": wl_masked,
        "isValid": valid,
        "aiSearchUsage": usage,
        "user": user["email"] if user else None,
    }


@app.post("/api/wizleads/config")
def update_wizleads_config(payload: UpdateWizLeadsConfigPayload, authorization: Optional[str] = Header(None)):
    """Saves WizLeads API key for the authenticated user and runtime environment."""
    user = get_current_user_optional(authorization)
    clean_key = (payload.apiKey or "").strip()
    if clean_key:
        if user:
            database.update_user_keys(user["id"], {"wizleads_api_key": clean_key})
        os.environ["WIZLEADS_API_KEY"] = clean_key

    # Validate key via WizLeads /ai/search/usage endpoint
    usage = None
    error_detail = None
    if clean_key:
        try:
            usage = WizLeadsClient(api_key=clean_key).check_usage()
        except WizLeadsCreditError as wce:
            error_detail = wce.message
        except Exception as e:
            error_detail = str(e)

    msg = f"WizLeads key saved for {user['email']}." if user else "WizLeads key saved successfully."
    return {
        "status": "ok" if not error_detail else "warning",
        "message": msg,
        "aiSearchUsage": usage,
        "validationError": error_detail,
    }


@app.get("/api/dashboard/stats")
def get_dashboard_stats(authorization: Optional[str] = Header(None)):
    """
    Returns actual dynamic dashboard statistics for the authenticated user:
    - Real leads extracted count
    - Enriched records count
    - Real search extractions list
    - Active background tasks
    - Configured API keys
    """
    user = get_current_user(authorization)
    user_keys = database.get_user_keys(user["id"])
    history = database.get_user_search_history(user["id"], limit=10)

    total_leads = sum(item.get("recordCount", 0) for item in history)
    total_enriched = sum(item.get("enrichedCount", 0) for item in history)
    total_searches = len(history)

    # Check key statuses
    keys_status = {
        "serpapi": bool((user_keys.get("serpapi_key", "").strip() or os.environ.get("SERPAPI_KEY", "").strip()) and not (user_keys.get("serpapi_key", "") or os.environ.get("SERPAPI_KEY", "")).startswith("your_")),
        "serper": bool((user_keys.get("serper_key", "").strip() or os.environ.get("SERPER_API_KEY", "").strip()) and not (user_keys.get("serper_key", "") or os.environ.get("SERPER_API_KEY", "")).startswith("your_")),
        "gemini": bool((user_keys.get("gemini_api_key", "").strip() or os.environ.get("GEMINI_API_KEY", "").strip()) and not (user_keys.get("gemini_api_key", "") or os.environ.get("GEMINI_API_KEY", "")).startswith("your_")),
        "leadocean": bool((user_keys.get("leadocean_api_key", "").strip() or os.environ.get("LEADOCEAN_API_KEY", "").strip()) and not (user_keys.get("leadocean_api_key", "") or os.environ.get("LEADOCEAN_API_KEY", "")).startswith("your_")),
        "wizleads": bool((user_keys.get("wizleads_api_key", "").strip() or os.environ.get("WIZLEADS_API_KEY", "").strip()) and not (user_keys.get("wizleads_api_key", "") or os.environ.get("WIZLEADS_API_KEY", "")).startswith("your_")),
    }
    keys_configured = sum(1 for v in keys_status.values() if v)

    # Check for active running collector tasks
    active_task = None
    for tid, task in reversed(list(COLLECTOR_TASKS.items())):
        if task.get("userId") == user["id"] and task.get("status") in ("running", "stopping"):
            active_task = get_collector_status(tid)
            break

    return {
        "status": "ok",
        "user": {
            "name": user.get("name") or user.get("email", "").split("@")[0],
            "email": user["email"],
            "role": user.get("role", "user"),
        },
        "stats": {
            "totalLeads": total_leads,
            "totalEnriched": total_enriched,
            "totalSearches": total_searches,
            "keysConfigured": keys_configured,
            "keysTotal": 5,
        },
        "keysStatus": keys_status,
        "activeTask": active_task,
        "recentHistory": history,
    }


@app.get("/api/assistant/status")
def assistant_status(authorization: Optional[str] = Header(None)):
    """Checks whether the user currently has an active Gemini API key configured."""
    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    user_gemini = user_keys.get("gemini_api_key", "").strip()
    if user_gemini and (user_gemini.startswith("test_") or user_gemini.startswith("your_")):
        user_gemini = ""
    api_key = user_gemini or os.environ.get("GEMINI_API_KEY", "").strip()
    has_key = bool(api_key and not api_key.startswith("your_") and not api_key.startswith("test_"))
    masked = (api_key[:4] + "..." + api_key[-4:]) if has_key and len(api_key) > 8 else ("configured" if has_key else "")
    return {
        "status": "ok",
        "hasGeminiKey": has_key,
        "maskedKey": masked,
        "engine": "Google Gemini",
    }


@app.post("/api/assistant/chat")
def assistant_chat(payload: AssistantChatPayload, authorization: Optional[str] = Header(None)):
    """
    Direct AI conversational research and company intelligence powered by Google Gemini.
    Uses the user's isolated Gemini API key (or key passed in payload, or fallback env).
    """
    query = (payload.message or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="Message cannot be empty.")

    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}

    explicit_key = (payload.geminiApiKey or "").strip()
    user_gemini = user_keys.get("gemini_api_key", "").strip() if user else ""
    if user_gemini and (user_gemini.startswith("test_") or user_gemini.startswith("your_")):
        user_gemini = ""

    api_key = explicit_key or user_gemini or os.environ.get("GEMINI_API_KEY", "").strip()

    if not api_key or api_key.startswith("test_") or api_key.startswith("your_"):
        raise HTTPException(
            status_code=400,
            detail="Gemini API Key is missing. Please provide your Gemini API Key in the chat bar or configure it in Platform Settings."
        )

    # Build conversation context
    conversation_text = ""
    if payload.history:
        for item in payload.history[-6:]:
            role_label = "User" if item.role == "user" else "Assistant"
            conversation_text += f"{role_label}: {item.content}\n"

    system_prompt = (
        "You are the AI Auto Scrapper B2B Research & Intelligence Assistant. "
        "You specialize in enterprise account discovery, decision-maker hierarchy (CEOs, VPs, Directors), "
        "email/phone prospecting strategies, company intelligence, and competitive benchmarking.\n"
        "Guidelines:\n"
        "1. Provide factual, concise, well-structured answers using GitHub markdown (tables, bullet points, bold headers).\n"
        "2. When identifying decision makers, structure them clearly: Full Name, Professional Title, Department, and LinkedIn profile format.\n"
        "3. When asked to write cold emails or outreach angles, make them compelling, value-oriented, and personalized.\n"
        "4. If asked to compare companies or analyze competitors, provide a clear comparison table.\n"
        "5. Be direct, authoritative, and extremely helpful for sales, recruiting, and business development professionals.\n"
    )

    full_prompt = f"{system_prompt}\nRecent Conversation:\n{conversation_text}\nUser Query: {query}\n\nProvide an exhaustive, professional response:"

    try:
        response_text = call_gemini_api(full_prompt, api_key=api_key, timeout=40)
        if not response_text:
            raise Exception("Gemini API returned an empty response. Please verify your Gemini API key has sufficient quota.")
    except Exception as e:
        logger.error(f"Gemini chat error: {e}")
        raise HTTPException(status_code=500, detail=f"Gemini API error: {str(e)}")

    suggested = [
        f"Find decision-maker emails and LinkedIn for this",
        f"Draft a personalized cold email pitch",
        f"Compare key competitors and market alternatives",
    ]

    return {
        "status": "ok",
        "message": {
            "id": f"msg-{int(time.time() * 1000)}",
            "role": "assistant",
            "content": response_text.strip(),
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "suggestedPrompts": suggested,
        },
        "engine": "Google Gemini 1.5",
        "hasKey": True,
    }


@app.get("/api/run-tests")
def run_unit_tests():
    """Runs the 15 LinkedInFinder unit tests and returns results."""
    try:
        import test_linkedin_finder
        loader = unittest.TestLoader()
        suite = loader.loadTestsFromModule(test_linkedin_finder)
        stream = io.StringIO()
        runner = unittest.TextTestRunner(stream=stream, verbosity=2)
        result = runner.run(suite)

        return {
            "success": result.wasSuccessful(),
            "totalTests": result.testsRun,
            "failures": len(result.failures),
            "errors": len(result.errors),
            "output": stream.getvalue(),
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"success": False, "error": str(e)})


def _find_linkedin_via_wizleads(
    client: WizLeadsClient,
    full_name: str,
    company: str,
    city: str = "",
    state: str = "",
) -> Dict[str, Any]:
    """Uses WizLeads AI Search to locate and verify a person's LinkedIn profile URL."""
    loc = ", ".join([p for p in [city, state] if p]).strip()
    prompt_parts = [f'"{full_name}"']
    if company:
        prompt_parts.append(f'at "{company}"')
    if loc:
        prompt_parts.append(f"in {loc}")
    prompt = "LinkedIn profile of " + " ".join(prompt_parts)
    view = client.ai_search(prompt=prompt, title=f"LI: {full_name[:40]}", max_wait=60)
    results_list = view.get("results") or []
    if not results_list:
        return {}
    preview_rows = (results_list[-1] or {}).get("preview") or []
    target_first = (full_name.split()[0] if full_name else "").lower()
    target_last = (full_name.split()[-1] if len(full_name.split()) > 1 else "").lower()
    comp_low = (company or "").lower().strip()

    best: Dict[str, Any] = {}
    best_score = -1
    for raw in preview_rows:
        norm = normalize_wizleads_profile_row(raw)
        li_url = norm.get("Profile URL") or ""
        pname = norm.get("Full name") or ""
        if not li_url or not pname:
            continue
        pl = pname.lower()
        score = 0
        if target_first and target_first in pl:
            score += 2
        if target_last and target_last in pl:
            score += 3
        pcomp = (norm.get("Company name") or "").lower()
        ptitle = (norm.get("Title") or "").lower()
        if comp_low and (comp_low in pcomp or pcomp in comp_low or comp_low in ptitle):
            score += 3
        if score > best_score:
            best_score = score
            best = norm

    if best and best_score >= 3:
        best["confidence"] = "High" if best_score >= 6 else "Medium"
        return best
    return {}


@app.post("/api/enrich/linkedin-rows")
def enrich_linkedin_rows(payload: EnrichRowsPayload, authorization: Optional[str] = Header(None)):
    records = payload.records
    user_config = payload.config or {}

    user = get_current_user_optional(authorization)
    engine = (payload.engine or user_config.get("engine") or "serpapi").lower().strip()

    # Priority: explicit client payload > user_config > database user_keys > environment
    client_key = (
        payload.serpapiKey
        or payload.serpApiKey
        or (payload.apiKey if engine != "wizleads" else None)
        or user_config.get("serpapiKey")
        or user_config.get("serpApiKey")
        or ""
    ).strip()

    if client_key:
        api_key = client_key
        if user:
            database.update_user_keys(user["id"], {"serpapi_key": client_key})
        os.environ["SERPAPI_KEY"] = client_key
    else:
        api_key = get_effective_user_key(user, "serpapi_key", fallback_env="SERPAPI_KEY")

    client_wl_key = (
        payload.wizleadsApiKey
        or payload.wizleadsKey
        or (payload.apiKey if engine == "wizleads" else None)
        or user_config.get("wizleadsApiKey")
        or ""
    ).strip()

    if client_wl_key:
        wl_key = client_wl_key
        if user:
            database.update_user_keys(user["id"], {"wizleads_api_key": client_wl_key})
        os.environ["WIZLEADS_API_KEY"] = client_wl_key
    else:
        wl_key = get_effective_user_key(user, "wizleads_api_key", fallback_env="WIZLEADS_API_KEY")

    if engine == "wizleads" and not wl_key:
        user_msg = f" for account {user['email']}" if user else ""
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "wizleads",
            "message": f"WizLeads API key is missing or unconfigured{user_msg}. Please enter a valid WizLeads key to proceed.",
            "records": records,
        }

    if engine in ("serpapi", "waterfall") and (not api_key or api_key.startswith("your_")) and not wl_key:
        user_msg = f" for account {user['email']}" if user else ""
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "serpapi",
            "message": f"SERPAPI_KEY is missing or unconfigured{user_msg}. Please enter a valid SerpAPI key (or switch to WizLeads) to proceed.",
            "records": records,
        }

    cfg = Config(
        min_confidence=user_config.get("minConfidence", "medium"),
        max_searches_per_row=int(user_config.get("maxSearches", 3)),
        accept_location_conflict=bool(user_config.get("allowLocationConflict", False)),
    )

    cache_path = str(BASE_DIR / "serp_cache.jsonl")
    wl_client = WizLeadsClient(api_key=wl_key) if wl_key else None

    try:
        client = SerpApiClient(api_key, cache_path=cache_path) if api_key and not api_key.startswith("your_") else None
        finder = LinkedInFinder(client, cfg) if client else None

        updated_records = []
        review_items = []
        found_count = 0

        for i, rec in enumerate(records):
            full_name = rec.get("personName") or rec.get("fullName") or rec.get("name") or ""
            company = rec.get("companyName") or rec.get("company") or ""
            city = rec.get("city") or ""
            state = rec.get("state") or rec.get("country") or ""
            title = rec.get("title") or ""

            # Direct WizLeads mode
            if engine == "wizleads" and wl_client:
                try:
                    w_hit = _find_linkedin_via_wizleads(wl_client, full_name, company, city, state)
                except WizLeadsCreditError as wce:
                    curr_rec = dict(rec)
                    curr_rec["enrichmentStatus"] = "out_of_credits"
                    curr_rec["notes"] = f"Paused: WizLeads out of credits ({wce.message})"
                    updated_records.append(curr_rec)
                    for rem_idx in range(i + 1, len(records)):
                        rem_rec = dict(records[rem_idx])
                        rem_rec["enrichmentStatus"] = "out_of_credits"
                        rem_rec["notes"] = f"Paused: WizLeads out of credits ({wce.message})"
                        updated_records.append(rem_rec)
                    return {
                        "status": "out_of_credits",
                        "outOfCredits": True,
                        "provider": "wizleads",
                        "message": f"WizLeads key issue or out of credits: {wce.message}. Please enter a new key to resume.",
                        "records": updated_records,
                        "summary": {"total": len(records), "found": found_count, "blank": len(records) - found_count, "searchesBilled": i, "reviewCount": len(review_items)},
                        "review": review_items,
                    }

                updated_rec = dict(rec)
                if w_hit and w_hit.get("Profile URL"):
                    found_count += 1
                    updated_rec["linkedinUrl"] = w_hit["Profile URL"]
                    updated_rec["matchStatus"] = f"Found ({w_hit.get('confidence', 'Medium')})"
                    updated_rec["confidenceLevel"] = w_hit.get("confidence", "Medium")
                    updated_rec["confidenceScore"] = 94 if w_hit.get("confidence") == "High" else 82
                    updated_rec["matchedName"] = w_hit.get("Full name") or ""
                    updated_rec["matchedHeadline"] = w_hit.get("Title") or ""
                    updated_rec["evidence"] = "Matched via WizLeads AI SalesNav Search"
                    updated_rec["enrichmentStatus"] = "enriched"
                    updated_rec["notes"] = "WizLeads verified profile match"
                    if w_hit.get("Email") and not updated_rec.get("email"):
                        updated_rec["email"] = w_hit["Email"]
                    if w_hit.get("Phone") and not updated_rec.get("phone"):
                        updated_rec["phone"] = w_hit["Phone"]
                else:
                    updated_rec["linkedinUrl"] = ""
                    updated_rec["matchStatus"] = "Not found via WizLeads"
                    updated_rec["enrichmentStatus"] = "not_found"
                    updated_rec["notes"] = "No verified profile found via WizLeads"
                updated_records.append(updated_rec)
                continue

            if not finder:
                # Waterfall with no SerpApi key configured -> run WizLeads
                if wl_client:
                    try:
                        w_hit = _find_linkedin_via_wizleads(wl_client, full_name, company, city, state)
                    except WizLeadsCreditError as wce:
                        return {
                            "status": "out_of_credits",
                            "outOfCredits": True,
                            "provider": "wizleads",
                            "message": wce.message,
                            "records": updated_records + records[i:],
                        }
                    updated_rec = dict(rec)
                    if w_hit and w_hit.get("Profile URL"):
                        found_count += 1
                        updated_rec["linkedinUrl"] = w_hit["Profile URL"]
                        updated_rec["matchStatus"] = f"Found ({w_hit.get('confidence', 'Medium')})"
                        updated_rec["confidenceLevel"] = w_hit.get("confidence", "Medium")
                        updated_rec["confidenceScore"] = 92
                        updated_rec["matchedName"] = w_hit.get("Full name") or ""
                        updated_rec["matchedHeadline"] = w_hit.get("Title") or ""
                        updated_rec["enrichmentStatus"] = "enriched"
                        updated_rec["notes"] = "Matched via WizLeads fallback"
                    else:
                        updated_rec["enrichmentStatus"] = "not_found"
                    updated_records.append(updated_rec)
                    continue

            lk = Lookup(
                row_index=i,
                full_name=full_name,
                company=company,
                city=city,
                state=state,
                title=title,
            ).prepare()

            try:
                res = finder.find(lk)
            except Exception as fe:
                msg = str(fe).lower()
                is_credit_err = isinstance(fe, FatalSerpError) or any(
                    k in msg for k in ("credit", "searches", "quota", "invalid api key", "unauthorized", "plan", "401", "402", "403", "429")
                )
                if is_credit_err:
                    # In waterfall mode, fallback to WizLeads if available!
                    if engine == "waterfall" and wl_client:
                        try:
                            w_hit = _find_linkedin_via_wizleads(wl_client, full_name, company, city, state)
                            updated_rec = dict(rec)
                            if w_hit and w_hit.get("Profile URL"):
                                found_count += 1
                                updated_rec["linkedinUrl"] = w_hit["Profile URL"]
                                updated_rec["matchStatus"] = f"Found ({w_hit.get('confidence', 'Medium')})"
                                updated_rec["confidenceLevel"] = w_hit.get("confidence", "Medium")
                                updated_rec["confidenceScore"] = 92
                                updated_rec["matchedName"] = w_hit.get("Full name") or ""
                                updated_rec["matchedHeadline"] = w_hit.get("Title") or ""
                                updated_rec["enrichmentStatus"] = "enriched"
                                updated_rec["notes"] = "SerpAPI exhausted; matched via WizLeads fallback"
                            else:
                                updated_rec["enrichmentStatus"] = "not_found"
                            updated_records.append(updated_rec)
                            continue
                        except WizLeadsCreditError:
                            pass

                    logger.error(f"Fatal SerpAPI credit/key error on record {i + 1}: {fe}")
                    # Preserve this record and subsequent records as paused with out_of_credits status
                    curr_rec = dict(rec)
                    curr_rec["enrichmentStatus"] = "out_of_credits"
                    curr_rec["notes"] = f"Paused: SerpAPI key is out of credits ({str(fe)})"
                    updated_records.append(curr_rec)

                    for rem_idx in range(i + 1, len(records)):
                        rem_rec = dict(records[rem_idx])
                        rem_rec["enrichmentStatus"] = "out_of_credits"
                        rem_rec["notes"] = f"Paused: SerpAPI key is out of credits ({str(fe)})"
                        updated_records.append(rem_rec)

                    return {
                        "status": "out_of_credits",
                        "outOfCredits": True,
                        "provider": "serpapi",
                        "message": f"SerpAPI key is out of search credits: {str(fe)}. Please enter a new key to resume.",
                        "records": updated_records,
                        "summary": {
                            "total": len(records),
                            "found": found_count,
                            "blank": len(records) - found_count,
                            "searchesBilled": client.calls if client else 0,
                            "reviewCount": len(review_items),
                        },
                        "review": review_items,
                    }
                else:
                    logger.warning(f"Non-credit error on record {i + 1}: {fe}")
                    err_rec = dict(rec)
                    err_rec["enrichmentStatus"] = "error"
                    err_rec["notes"] = f"Error: {fe}"
                    updated_records.append(err_rec)
                    continue

            # If waterfall mode and SerpAPI returned nothing, try WizLeads fallback!
            if not res.url and engine == "waterfall" and wl_client:
                try:
                    w_hit = _find_linkedin_via_wizleads(wl_client, full_name, company, city, state)
                    if w_hit and w_hit.get("Profile URL"):
                        found_count += 1
                        updated_rec = dict(rec)
                        updated_rec["linkedinUrl"] = w_hit["Profile URL"]
                        updated_rec["matchStatus"] = f"Found ({w_hit.get('confidence', 'Medium')})"
                        updated_rec["confidenceLevel"] = w_hit.get("confidence", "Medium")
                        updated_rec["confidenceScore"] = 92
                        updated_rec["matchedName"] = w_hit.get("Full name") or ""
                        updated_rec["matchedHeadline"] = w_hit.get("Title") or ""
                        updated_rec["evidence"] = "Matched via WizLeads fallback"
                        updated_rec["enrichmentStatus"] = "enriched"
                        updated_rec["notes"] = "WizLeads fallback match"
                        updated_records.append(updated_rec)
                        continue
                except WizLeadsCreditError:
                    pass

            if res.url:
                found_count += 1

            for cand in res.review:
                review_items.append({
                    "inputRow": i + 1,
                    "inputName": full_name,
                    "inputCompany": company,
                    "inputCity": city,
                    "candidateUrl": cand.url,
                    "candidateName": cand.result_name,
                    "candidateHeadline": cand.headline,
                    "reasons": "; ".join(cand.reasons) or "Multiple equally good matches",
                    "evidence": cand.evidence(),
                })

            updated_rec = dict(rec)
            # PRECISION OVER RECALL: Blank when not verified!
            updated_rec["linkedinUrl"] = res.url if res.url else ""
            updated_rec["matchStatus"] = res.status
            updated_rec["confidenceLevel"] = res.confidence or ""
            updated_rec["confidenceScore"] = 96 if res.confidence == "High" else (84 if res.confidence == "Medium" else None)
            updated_rec["matchedName"] = res.matched_name or ""
            updated_rec["matchedHeadline"] = res.headline or ""
            updated_rec["evidence"] = res.evidence or ""
            updated_rec["enrichmentStatus"] = "enriched" if res.url else ("not_found" if res.status == "Not found" else "idle")
            updated_rec["notes"] = f"SerpAPI verification: {res.status}"

            updated_records.append(updated_rec)

        return {
            "status": "ok",
            "records": updated_records,
            "summary": {
                "total": len(records),
                "found": found_count,
                "blank": len(records) - found_count,
                "searchesBilled": client.calls,
                "reviewCount": len(review_items),
            },
            "review": review_items,
        }

    except FatalSerpError as e:
        logger.error(f"Fatal SerpAPI error before processing: {e}")
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "serpapi",
            "message": f"SerpAPI key is out of credits: {str(e)}",
            "records": [
                {**r, "enrichmentStatus": "out_of_credits", "notes": f"Paused: SerpAPI key is out of credits ({str(e)})"}
                for r in records
            ],
            "summary": {"total": len(records), "found": 0, "blank": len(records), "searchesBilled": 0, "reviewCount": 0},
            "review": [],
        }
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Scraper error: {str(e)}")


@app.post("/api/enrich/linkedin-file")
async def enrich_linkedin_file(
    file: UploadFile = File(...),
    min_confidence: str = Form("medium"),
    max_searches: int = Form(3),
    allow_location_conflict: bool = Form(False),
    api_key: Optional[str] = Form(None),
    authorization: Optional[str] = Header(None),
):
    user = get_current_user_optional(authorization)
    effective_key = (api_key or "").strip()
    if effective_key:
        if user:
            database.update_user_keys(user["id"], {"serpapi_key": effective_key})
        os.environ["SERPAPI_KEY"] = effective_key
    else:
        effective_key = get_effective_user_key(user, "serpapi_key", fallback_env="SERPAPI_KEY")

    if not effective_key or effective_key.startswith("your_"):
        user_msg = f" for account {user['email']}" if user else " in .env"
        raise HTTPException(
            status_code=400,
            detail=f"SERPAPI_KEY is not configured{user_msg}. Please configure your key in Platform Settings to run live SerpAPI extraction."
        )

    temp_dir = tempfile.mkdtemp()
    filename = file.filename or "uploaded_spreadsheet.xlsx"
    in_path = os.path.join(temp_dir, filename)

    contents = await file.read()
    with open(in_path, "wb") as f:
        f.write(contents)

    out_filename = f"{Path(filename).stem}_decision_maker_linkedin.xlsx"
    out_path = os.path.join(temp_dir, out_filename)

    cfg = Config(
        min_confidence=min_confidence,
        max_searches_per_row=max_searches,
        accept_location_conflict=allow_location_conflict,
    )

    try:
        summary = process_file(
            input_path=in_path,
            output_path=out_path,
            api_key=effective_key,
            cfg=cfg,
            cache_path=str(BASE_DIR / "serp_cache.jsonl"),
        )

        file_id = f"file_{uuid.uuid4().hex[:12]}"
        TEMP_STORAGE[file_id] = Path(out_path)

        # Read back enriched table rows for frontend table display
        results_df = pd.read_excel(out_path, sheet_name="Results").fillna("")

        # Read review items if available
        review_records = []
        try:
            review_df = pd.read_excel(out_path, sheet_name="Review (unverified)").fillna("")
            review_records = review_df.to_dict(orient="records")
        except Exception:
            pass

        return {
            "success": True,
            "summary": summary,
            "downloadUrl": f"/api/download/{file_id}",
            "fileName": out_filename,
            "records": results_df.to_dict(orient="records"),
            "review": review_records,
        }

    except FatalSerpError as e:
        raise HTTPException(status_code=400, detail=f"SerpAPI fatal error: {str(e)}")
    except Exception as e:
        traceback.print_exc()
        raise HTTPException(status_code=500, detail=f"Failed to process spreadsheet: {str(e)}")


@app.get("/api/download/{file_id}")
def download_generated_file(file_id: str):
    file_path = TEMP_STORAGE.get(file_id)
    if not file_path or not file_path.exists():
        raise HTTPException(status_code=404, detail="File not found or expired")
    return FileResponse(
        path=str(file_path),
        filename=file_path.name,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


class StartCollectorPayload(BaseModel):
    keywords: List[str] = []
    country: Optional[str] = ""
    state: Optional[str] = ""
    city: Optional[str] = ""
    targetCount: Optional[int] = 50
    titles: Optional[List[str]] = None
    companySize: Optional[str] = "all"
    enrichCompany: Optional[bool] = True
    verifyWithGemini: Optional[bool] = True
    searchType: Optional[str] = "profiles"  # "profiles" | "companies"
    engine: Optional[str] = "auto"  # "auto" | "wizleads" | "serp"
    salesnavUrl: Optional[str] = None
    enrichEmails: Optional[bool] = False
    geminiApiKey: Optional[str] = None
    gemini_api_key: Optional[str] = None
    serpapiKey: Optional[str] = None
    serpapi_key: Optional[str] = None
    serperKey: Optional[str] = None
    serper_key: Optional[str] = None
    wizleadsApiKey: Optional[str] = None
    wizleads_api_key: Optional[str] = None


class VerifyGeminiPayload(BaseModel):
    geminiApiKey: Optional[str] = None


class VerifyRecordsPayload(BaseModel):
    records: List[Dict[str, Any]]
    geminiApiKey: Optional[str] = None


class ParseIdeaPayload(BaseModel):
    idea: str
    geminiApiKey: Optional[str] = None


def _run_wizleads_collector_scrape(
    task_id: str,
    cfg: CollectorConfig,
    wl_key: str,
    search_type: str = "profiles",
    salesnav_url: Optional[str] = None,
    enrich_emails: bool = False,
    stop_event: Optional[threading.Event] = None,
) -> List[Dict[str, Any]]:
    """
    Runs WizLeads live LinkedIn Sales Navigator Profile Search or Company Search.
    Supports both keyword/natural-language prompts (POST /ai/search + optional task scrape)
    and direct Sales Navigator URLs (POST /tasks/add).
    """
    task = COLLECTOR_TASKS[task_id]
    wl_client = WizLeadsClient(api_key=wl_key)
    is_company = search_type == "companies"
    collected: List[Dict[str, Any]] = []

    def _convert_row(raw: Dict[str, Any]) -> Dict[str, Any]:
        if is_company:
            norm = normalize_wizleads_company_row(raw)
            return {
                "Company name": norm.get("Company name", ""),
                "Company website": norm.get("Company website", ""),
                "Company LinkedIn URL": norm.get("Company LinkedIn URL", ""),
                "Industry": norm.get("Industry", ""),
                "Company size": norm.get("Company size", ""),
                "Headquarters": norm.get("Headquarters", ""),
                "Description": norm.get("Description", ""),
                "Full name": "",
                "Title": "",
                "Profile URL": norm.get("Company LinkedIn URL", ""),
                "Location": norm.get("Headquarters", ""),
                "Company data source": "WizLeads API",
                "Contact type": "WizLeads Company",
                "Date collected": time.strftime("%Y-%m-%d"),
            }
        else:
            norm = normalize_wizleads_profile_row(raw)
            return {
                "Company name": norm.get("Company name", ""),
                "Company website": norm.get("Company website", ""),
                "Company LinkedIn URL": norm.get("Company LinkedIn URL", ""),
                "Industry": norm.get("Industry", ""),
                "Company size": norm.get("Company size", ""),
                "Headquarters": norm.get("Location", ""),
                "Full name": norm.get("Full name", ""),
                "Title": norm.get("Title", ""),
                "Profile URL": norm.get("Profile URL", ""),
                "Email": norm.get("Email", ""),
                "Location": norm.get("Location", ""),
                "Decision maker name": norm.get("Full name", ""),
                "Decision maker title": norm.get("Title", ""),
                "Decision maker LinkedIn URL": norm.get("Profile URL", ""),
                "Company data source": "WizLeads API",
                "Contact type": "WizLeads Profile",
                "Date collected": time.strftime("%Y-%m-%d"),
            }

    if salesnav_url and salesnav_url.strip():
        task["activeEngine"] = "wizleads"
        task["latestQuery"] = salesnav_url.strip()
        task["progressMessage"] = "Submitting Sales Navigator URL to WizLeads scraper..."
        wl_task_type = "salesnav-company" if is_company else "salesnav-profile"
        flag = "" if is_company else " OPEN_PROFILE"
        wl_tid = wl_client.create_salesnav_task(
            links=[salesnav_url.strip()],
            task_type=wl_task_type,
            name=f"AutoScrapper_{int(time.time())}{flag}",
            enrich_emails=enrich_emails and not is_company,
            split_searches=cfg.target_count > 1000,
        )
        task["progressMessage"] = f"WizLeads scraping task {wl_tid} running..."
        raw_rows = wl_client.poll_and_download_task(
            wl_tid,
            on_progress=lambda d: task.__setitem__(
                "progressMessage",
                f"WizLeads {d.get('status', 'In Progress')} ({sum(d.get('dones', {}).values()) if isinstance(d.get('dones'), dict) else 0} scraped)..."
            ),
            stop_event=stop_event,
        )
        for raw in raw_rows[: cfg.target_count]:
            row = _convert_row(raw)
            collected.append(row)
        task["records"] = collected
        task["totalCollected"] = len(collected)
        return collected

    # Natural-language / Keyword AI Search on WizLeads
    loc_parts = [p for p in [cfg.city, cfg.state, cfg.country] if p]
    loc_str = ", ".join(loc_parts)
    kw_str = ", ".join(cfg.keywords)
    size_str = f" with company size {cfg.company_size_filter}" if cfg.company_size_filter and cfg.company_size_filter != "all" else ""

    if is_company:
        prompt = f"B2B companies in {kw_str}" + (f" located in {loc_str}" if loc_str else "") + size_str
    else:
        titles_str = ", ".join(cfg.titles[:8]) if cfg.titles else "CEO, Founder, Owner, Director, VP"
        prompt = f"{titles_str} at {kw_str} companies" + (f" located in {loc_str}" if loc_str else "") + size_str

    task["activeEngine"] = "wizleads"
    task["latestQuery"] = prompt
    task["progressMessage"] = f"Running WizLeads AI {'Company' if is_company else 'Profile'} Search: {prompt[:60]}..."

    view = wl_client.ai_search(prompt=prompt, title=f"AS: {kw_str[:40]}", max_wait=90, stop_event=stop_event)
    results_list = view.get("results") or []
    if not results_list:
        return []

    latest_run = results_list[-1] or {}
    preview_rows = latest_run.get("preview") or []
    for raw in preview_rows[: cfg.target_count]:
        collected.append(_convert_row(raw))

    task["records"] = list(collected)
    task["totalCollected"] = len(collected)
    task["progressMessage"] = f"WizLeads found {latest_run.get('count', len(collected))} total matches ({len(collected)} loaded)."

    # If user wants more than 25 results OR wants work emails enriched in-place, run AI search scraping task
    need_full_task = (
        not (stop_event and stop_event.is_set())
        and view.get("job_id")
        and latest_run.get("run") is not None
        and (
            (cfg.target_count > 25 and int(latest_run.get("count") or 0) > len(collected))
            or (not is_company and enrich_emails)
        )
    )

    if need_full_task:
        try:
            task["progressMessage"] = f"Creating WizLeads scraping task for up to {cfg.target_count} records..."
            flag = "" if is_company else " OPEN_PROFILE"
            wl_tid = wl_client.create_task_from_ai_search(
                job_id=view["job_id"],
                run=int(latest_run.get("run", 1)),
                name=f"AutoScrapper_{kw_str[:20]}{flag}",
                preview=cfg.target_count <= 100,
                enrich_emails=enrich_emails and not is_company,
            )
            if wl_tid:
                full_raw = wl_client.poll_and_download_task(
                    wl_tid,
                    on_progress=lambda d: task.__setitem__(
                        "progressMessage",
                        f"WizLeads scraping task: {d.get('status', 'In Progress')} ({sum(d.get('dones', {}).values()) if isinstance(d.get('dones'), dict) else len(collected)} items)..."
                    ),
                    stop_event=stop_event,
                    max_wait=240,
                )
                if full_raw:
                    collected = [_convert_row(r) for r in full_raw[: cfg.target_count]]
                    task["records"] = collected
                    task["totalCollected"] = len(collected)
        except WizLeadsCreditError:
            raise
        except Exception as te:
            logger.warning(f"WizLeads full task warning (keeping preview rows): {te}")

    return collected[: cfg.target_count]


def _run_collector_thread(
    task_id: str,
    cfg: CollectorConfig,
    verify_with_gemini: bool = True,
    gemini_api_key: Optional[str] = None,
    wizleads_api_key: Optional[str] = None,
    search_type: str = "profiles",
    engine: str = "auto",
    salesnav_url: Optional[str] = None,
    enrich_emails: bool = False,
):
    task = COLLECTOR_TASKS[task_id]
    stop_evt = threading.Event()
    task["stopEvent"] = stop_evt

    def on_event(event: Dict[str, Any]):
        task["events"].append(event)
        etype = event.get("type")
        if etype == "query_start":
            task["latestQuery"] = event.get("query", "")
            task["activeEngine"] = event.get("engine", "")
            task["progressMessage"] = f"Searching {event.get('engine', '').upper()} for {event.get('query', '')[:40]}..."
        elif etype == "profile_found":
            prof = event.get("profile")
            if prof and len(task["records"]) < cfg.target_count:
                prof["Profile URL"] = clean_linkedin_url(prof.get("Profile URL", ""), prof.get("Full name", ""), prof.get("Company name", ""))
                task["records"].append(prof)
                task["totalCollected"] = len(task["records"])
                task["progressMessage"] = f"Found {prof.get('Full name')} at {prof.get('Company name')}"
                # Incremental background persistence every 5 leads so closing page never loses data
                if len(task["records"]) % 5 == 0 and task.get("userId") and task.get("historyId"):
                    try:
                        database.update_search_history(
                            history_id=task["historyId"],
                            user_id=task["userId"],
                            records=task["records"],
                            status="running",
                        )
                    except Exception as he:
                        logger.warning(f"Error persisting incremental history: {he}")
        elif etype == "target_reached":
            task["progressMessage"] = event.get("message", "Target profile count reached!")
        elif etype == "enrich_start":
            task["progressMessage"] = "Enriching company industry & size without guessing..."
        elif etype == "company_enriched":
            task["progressMessage"] = f"Enriched {event.get('company')}: {event.get('industry')}"
        elif etype == "gemini_verification_start":
            task["progressMessage"] = event.get("message", "Checking and cleaning details with Gemini AI...")
        elif etype == "gemini_progress":
            task["progressMessage"] = event.get("message", "Auditing leads with Gemini AI...")
        elif etype == "gemini_verification_done":
            task["progressMessage"] = event.get("message", "Gemini AI verified and cleaned all records.")
        elif etype == "completed":
            task["progressMessage"] = event.get("message", "Scraping completed.")

    try:
        wl_key = (wizleads_api_key or os.environ.get("WIZLEADS_API_KEY", "")).strip()
        eng = (engine or "auto").lower().strip()
        collector = KeywordLinkedInCollector(config=cfg, on_event=on_event)
        task["collector"] = collector

        rows: List[Dict[str, Any]] = []
        used_wizleads = False
        wl_credit_err: Optional[WizLeadsCreditError] = None

        # Use WizLeads when explicitly selected, when SalesNav URL is provided, when Company Search is requested with WizLeads key, or in auto waterfall if WizLeads key is available
        if (eng == "wizleads" or salesnav_url or (eng == "auto" and wl_key)) and wl_key:
            try:
                rows = _run_wizleads_collector_scrape(
                    task_id=task_id,
                    cfg=cfg,
                    wl_key=wl_key,
                    search_type=search_type,
                    salesnav_url=salesnav_url,
                    enrich_emails=enrich_emails,
                    stop_event=stop_evt,
                )
                used_wizleads = True
            except WizLeadsCreditError as wce:
                wl_credit_err = wce
                if eng == "wizleads":
                    task["status"] = "out_of_credits"
                    task["provider"] = "wizleads"
                    task["error"] = wce.message
                    task["progressMessage"] = f"Paused: WizLeads key issue / out of credits: {wce.message}"
                    return
                logger.warning(f"WizLeads auto-collector fallback to SerpApi/Serper/Web due to credit error: {wce}")

        if not used_wizleads or (eng == "auto" and len(rows) < cfg.target_count and not salesnav_url and search_type != "companies" and not stop_evt.is_set()):
            if search_type == "companies" and not rows and not used_wizleads:
                # Company search via SerpApi / Serper if WizLeads wasn't available
                loc_str = ", ".join([p for p in [cfg.city, cfg.state, cfg.country] if p])
                serp_key = (cfg.serpapi_key or "").strip()
                serper_k = (cfg.serper_key or "").strip()
                if wl_credit_err and not serp_key and not serper_k:
                    task["status"] = "out_of_credits"
                    task["provider"] = "wizleads"
                    task["error"] = wl_credit_err.message
                    task["progressMessage"] = f"Paused: WizLeads key is out of credits: {wl_credit_err.message}"
                    return
                comp_rows: List[Dict[str, Any]] = []
                for kw in cfg.keywords:
                    if len(comp_rows) >= cfg.target_count or stop_evt.is_set():
                        break
                    q = f'site:linkedin.com/company "{kw}" {loc_str}'.strip()
                    task["activeEngine"] = "serper" if serper_k else "serpapi"
                    task["latestQuery"] = q
                    hits: List[Dict[str, Any]] = []
                    if serper_k:
                        from decision_maker_finder import serper_search
                        hits = serper_search(q, serper_k, num=min(20, cfg.target_count))
                    elif serp_key:
                        from decision_maker_finder import serp_search
                        hits = serp_search(q, serp_key, num=min(20, cfg.target_count))
                    for h in hits:
                        if len(comp_rows) >= cfg.target_count:
                            break
                        link = str(h.get("link") or "")
                        if "linkedin.com/company/" not in link.lower():
                            continue
                        cname = re.sub(r"\s*[|·\-–].*LinkedIn.*$", "", str(h.get("title") or ""), flags=re.I).strip()
                        comp_rows.append({
                            "Company name": cname,
                            "Company LinkedIn URL": link.split("?")[0],
                            "Profile URL": link.split("?")[0],
                            "Industry": kw,
                            "Headquarters": loc_str,
                            "Description": str(h.get("snippet") or "")[:240],
                            "Company data source": "Serper / SerpApi",
                            "Contact type": "Company Search",
                            "Date collected": time.strftime("%Y-%m-%d"),
                        })
                rows = comp_rows
            elif not used_wizleads or (eng == "auto" and len(rows) < cfg.target_count and search_type != "companies"):
                remaining_cfg = cfg
                if rows:
                    rem = cfg.target_count - len(rows)
                    remaining_cfg = CollectorConfig(**{**cfg.__dict__, "target_count": rem})
                    collector = KeywordLinkedInCollector(config=remaining_cfg, on_event=on_event)
                    task["collector"] = collector
                web_rows = collector.run()
                rows = (rows + web_rows)[:cfg.target_count]

        if wl_credit_err and not rows:
            task["status"] = "out_of_credits"
            task["provider"] = "wizleads"
            task["error"] = wl_credit_err.message
            task["progressMessage"] = f"Paused: WizLeads key is out of credits: {wl_credit_err.message}"
            return

        # STRICTLY enforce exact target count: NEVER more, NEVER less!
        rows = rows[:cfg.target_count]
        for r in rows:
            if search_type != "companies" and r.get("Profile URL"):
                r["Profile URL"] = clean_linkedin_url(r.get("Profile URL", ""), r.get("Full name", ""), r.get("Company name", ""))

        # Gemini AI Verification & Column Normalization (profiles only)
        if verify_with_gemini and rows and search_type != "companies":
            g_key = (gemini_api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
            if g_key:
                task["progressMessage"] = f"Auditing {len(rows)} leads with Gemini AI (Name, Title, Location)..."
                on_event({
                    "type": "gemini_verification_start",
                    "message": f"Auditing {len(rows)} leads with Gemini AI (Name only in name, Title in designation, etc.)...",
                })
                try:
                    cleaned_rows = audit_leads_with_gemini(
                        rows,
                        api_key=g_key,
                        on_progress=lambda cur, tot, msg: on_event({"type": "gemini_progress", "current": cur, "total": tot, "message": msg}),
                    )
                    if cleaned_rows:
                        rows = cleaned_rows
                        task["geminiVerified"] = True
                        on_event({
                            "type": "gemini_verification_done",
                            "message": f"Gemini AI verified and normalized all {len(rows)} records successfully.",
                        })
                except Exception as ge:
                    logger.warning(f"Gemini verification error: {ge}")

        task["records"] = rows
        task["totalCollected"] = len(rows)

        # Generate output Excel file with verified exact records
        temp_dir = tempfile.mkdtemp()
        kw_slug = re.sub(r"[^a-zA-Z0-9]+", "_", cfg.keywords[0] if cfg.keywords else "leads")[:20]
        out_filename = f"linkedin_profiles_{kw_slug}_{int(time.time())}.xlsx"
        out_path = Path(temp_dir) / out_filename
        collector.collected_rows = rows
        collector.write_excel(out_path)

        file_id = f"col_{uuid.uuid4().hex[:12]}"
        TEMP_STORAGE[file_id] = out_path
        task["fileId"] = file_id
        task["downloadUrl"] = f"/api/download/{file_id}"
        task["fileName"] = out_filename
        final_status = "stopped" if collector.stop_requested.is_set() else "completed"
        task["status"] = final_status
        task["progressMessage"] = (
            f"Done! Exactly {len(rows)} verified profiles cleaned with Gemini AI and saved to your history."
            if task.get("geminiVerified")
            else f"Done! Exactly {len(rows)} verified profiles saved to your history."
        )

        # Commit final complete dataset to user's database history
        try:
            if task.get("userId") and task.get("historyId"):
                database.update_search_history(
                    history_id=task["historyId"],
                    user_id=task["userId"],
                    records=rows,
                    status=final_status,
                )
            elif task.get("userId"):
                h = database.save_search_history(
                    user_id=task["userId"],
                    module_type="keyword-collector",
                    search_query=task.get("searchQuery", "Keyword Scraper"),
                    records=rows,
                    filters=task.get("filters", {}),
                    status=final_status,
                )
                task["historyId"] = h["id"]
        except Exception as db_err:
            logger.warning(f"Error persisting final search history: {db_err}")

    except (CreditLimitError, CollectorCreditError, WizLeadsCreditError) as ce:
        prov = getattr(ce, "provider", None) or ("wizleads" if isinstance(ce, WizLeadsCreditError) else "serpapi")
        err_msg = getattr(ce, "message", None) or str(ce)
        task["status"] = "out_of_credits"
        task["provider"] = prov
        task["error"] = err_msg
        task["progressMessage"] = f"Paused: {prov} key is out of credits ({err_msg})"
    except Exception as e:
        traceback.print_exc()
        task["status"] = "error"
        task["error"] = str(e)
        task["progressMessage"] = f"Error during scraping: {str(e)}"
        try:
            if task.get("userId") and task.get("historyId"):
                database.update_search_history(
                    history_id=task["historyId"],
                    user_id=task["userId"],
                    records=task.get("records", []),
                    status="error",
                )
        except Exception:
            pass


@app.post("/api/collector/start")
def start_keyword_collector(payload: StartCollectorPayload, authorization: Optional[str] = Header(None)):
    clean_kws = [k.strip() for k in (payload.keywords or []) if k.strip()]
    salesnav_url = (payload.salesnavUrl or "").strip() or None
    if not clean_kws and not salesnav_url:
        raise HTTPException(status_code=400, detail="At least one keyword or Sales Navigator URL is required.")
    if not clean_kws and salesnav_url:
        clean_kws = ["Sales Navigator Scrape"]

    user = get_current_user_optional(authorization)
    user_id = user["id"] if user else None
    user_keys = database.get_user_keys(user["id"]) if user else {}

    target = max(1, min(int(payload.targetCount or 50), 2000))
    titles = payload.titles if payload.titles else ["CEO", "Founder", "COO", "Owner", "Director", "VP"]

    verify_gemini = bool(payload.verifyWithGemini) if payload.verifyWithGemini is not None else True
    gemini_key = (payload.geminiApiKey or payload.gemini_api_key or user_keys.get("gemini_api_key", "") or os.environ.get("GEMINI_API_KEY", "")).strip()
    serpapi_k = (payload.serpapiKey or payload.serpapi_key or user_keys.get("serpapi_key", "") or os.environ.get("SERPAPI_KEY", "")).strip()
    serper_k = (payload.serperKey or payload.serper_key or user_keys.get("serper_key", "") or os.environ.get("SERPER_API_KEY", "")).strip()
    wizleads_k = (payload.wizleadsApiKey or payload.wizleads_api_key or user_keys.get("wizleads_api_key", "") or os.environ.get("WIZLEADS_API_KEY", "")).strip()

    search_type = (payload.searchType or "profiles").lower().strip()
    engine = (payload.engine or "auto").lower().strip()
    if engine == "wizleads" and not wizleads_k:
        raise HTTPException(status_code=400, detail="WizLeads API key is missing or unconfigured. Please configure your WizLeads API Key in Settings.")

    cfg = CollectorConfig(
        keywords=clean_kws,
        country=payload.country or "",
        state=payload.state or "",
        city=payload.city or "",
        target_count=target,
        titles=titles,
        company_size_filter=payload.companySize or "all",
        enrich_company=bool(payload.enrichCompany),
        delay_range=(0.4, 0.9),
        gemini_api_key=gemini_key,
        serper_api_key=serper_k,
        serpapi_key=serpapi_k,
    )

    city_suffix = f" in {payload.city}" if payload.city else (f" ({payload.country})" if payload.country else "")
    prefix = "[Company Search] " if search_type == "companies" else ""
    search_title = prefix + ((", ".join(clean_kws) if clean_kws else "Keyword Scraper") + city_suffix)

    filter_dict = {
        "keywords": clean_kws,
        "country": payload.country or "",
        "state": payload.state or "",
        "city": payload.city or "",
        "targetCount": target,
        "titles": titles,
        "companySize": payload.companySize or "all",
        "enrichCompany": bool(payload.enrichCompany),
        "verifyWithGemini": verify_gemini,
        "searchType": search_type,
        "engine": engine,
    }

    history_id = None
    if user_id:
        h = database.save_search_history(
            user_id=user_id,
            module_type="keyword-collector",
            search_query=search_title,
            records=[],
            filters=filter_dict,
            status="running",
        )
        history_id = h["id"]

    task_id = f"task_{uuid.uuid4().hex[:10]}"
    COLLECTOR_TASKS[task_id] = {
        "id": task_id,
        "userId": user_id,
        "historyId": history_id,
        "searchQuery": search_title,
        "filters": filter_dict,
        "status": "running",
        "target": target,
        "records": [],
        "events": [],
        "latestQuery": "",
        "activeEngine": "ddg",
        "progressMessage": "Initializing scraping workers in background...",
        "downloadUrl": None,
        "fileId": None,
        "fileName": None,
        "createdAt": time.time(),
        "error": None,
        "provider": None,
        "collector": None,
        "geminiVerified": False,
    }

    t = threading.Thread(
        target=_run_collector_thread,
        args=(
            task_id,
            cfg,
            verify_gemini,
            gemini_key,
            wizleads_k,
            search_type,
            engine,
            salesnav_url,
            bool(payload.enrichEmails),
        ),
        daemon=True,
    )
    t.start()

    return {
        "taskId": task_id,
        "historyId": history_id,
        "status": "running",
        "target": target,
        "keywords": clean_kws,
        "searchQuery": search_title,
        "verifyWithGemini": verify_gemini,
    }


@app.get("/api/collector/active")
def get_active_collector_task(authorization: Optional[str] = Header(None)):
    """
    Returns any active or currently running scraping task for this user so they can reconnect
    when refreshing, switching tabs, switching sections, or returning after closing the page.
    """
    user = get_current_user_optional(authorization)
    user_id = user["id"] if user else None

    # Priority 1: Actively running or stopping tasks
    for tid, task in reversed(list(COLLECTOR_TASKS.items())):
        task_user = task.get("userId")
        if (user_id and task_user == user_id) or (not user_id and not task_user):
            if task.get("status") in ("running", "stopping"):
                status_payload = get_collector_status(tid)
                return {
                    "hasActiveTask": True,
                    "task": status_payload,
                    "searchQuery": task.get("searchQuery", ""),
                    "filters": task.get("filters", {}),
                    "historyId": task.get("historyId"),
                }

    # Priority 2: Recently finished tasks (within last 30 minutes)
    for tid, task in reversed(list(COLLECTOR_TASKS.items())):
        task_user = task.get("userId")
        if (user_id and task_user == user_id) or (not user_id and not task_user):
            if time.time() - task.get("createdAt", 0) < 1800:
                status_payload = get_collector_status(tid)
                return {
                    "hasActiveTask": False,
                    "recentTask": status_payload,
                    "searchQuery": task.get("searchQuery", ""),
                    "filters": task.get("filters", {}),
                    "historyId": task.get("historyId"),
                }

    return {"hasActiveTask": False, "task": None}


@app.get("/api/collector/status/{task_id}")
def get_collector_status(task_id: str, from_index: int = 0):
    task = COLLECTOR_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Collector task not found.")

    all_records = task["records"]
    new_records = all_records[from_index:] if from_index < len(all_records) else []

    return {
        "taskId": task_id,
        "status": task["status"],
        "target": task["target"],
        "totalCollected": len(all_records),
        "records": all_records,
        "newRecords": new_records,
        "latestQuery": task.get("latestQuery", ""),
        "activeEngine": task.get("activeEngine", ""),
        "progressMessage": task.get("progressMessage", ""),
        "downloadUrl": task.get("downloadUrl"),
        "fileName": task.get("fileName"),
        "error": task.get("error"),
        "provider": task.get("provider"),
        "historyId": task.get("historyId"),
        "searchQuery": task.get("searchQuery", ""),
    }


@app.post("/api/collector/stop/{task_id}")
def stop_collector(task_id: str, authorization: Optional[str] = Header(None)):
    user = get_current_user_optional(authorization)
    task = COLLECTOR_TASKS.get(task_id)
    if not task:
        return {
            "taskId": task_id,
            "status": "stopped",
            "totalCollected": 0,
            "downloadUrl": None,
            "progressMessage": "Scraping task stopped or already finished.",
        }

    collector = task.get("collector")
    if collector:
        collector.stop()
    if task.get("stopEvent"):
        task["stopEvent"].set()

    task["status"] = "stopped"
    task["progressMessage"] = "Scraping interrupted by user. Saved extracted leads to history."

    # If Excel not yet generated, generate from current rows
    if not task.get("downloadUrl") and task.get("records"):
        try:
            temp_dir = tempfile.mkdtemp()
            out_filename = f"linkedin_profiles_partial_{int(time.time())}.xlsx"
            out_path = Path(temp_dir) / out_filename
            collector.write_excel(out_path)
            file_id = f"col_{uuid.uuid4().hex[:12]}"
            TEMP_STORAGE[file_id] = out_path
            task["fileId"] = file_id
            task["downloadUrl"] = f"/api/download/{file_id}"
            task["fileName"] = out_filename
        except Exception as e:
            logger.error(f"Error writing partial Excel: {e}")

    # Immediately save whatever was extracted so far to database history!
    if task.get("userId") and task.get("historyId"):
        try:
            database.update_search_history(
                history_id=task["historyId"],
                user_id=task["userId"],
                records=task.get("records", []),
                status="stopped",
            )
        except Exception as e:
            logger.error(f"Error updating search history on stop: {e}")

    return {
        "taskId": task_id,
        "status": task["status"],
        "totalCollected": len(task["records"]),
        "downloadUrl": task.get("downloadUrl"),
        "progressMessage": task["progressMessage"],
    }


@app.post("/api/collector/export-current/{task_id}")
@app.get("/api/collector/export-current/{task_id}")
def export_current_collector_data(task_id: str):
    """Generates an Excel spreadsheet of whatever has been collected so far and returns download URL."""
    task = COLLECTOR_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Collector task not found.")

    records = list(task.get("records", []))
    if not records:
        raise HTTPException(status_code=400, detail="No records collected yet.")

    collector = task.get("collector")
    temp_dir = tempfile.mkdtemp()
    out_filename = f"linkedin_profiles_partial_{int(time.time())}.xlsx"
    out_path = Path(temp_dir) / out_filename

    if collector:
        collector.collected_rows = records
        collector.write_excel(out_path)
    else:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Profiles"
        headers = list(records[0].keys())
        ws.append(headers)
        for r in records:
            ws.append([r.get(h, "") for h in headers])
        wb.save(out_path)

    file_id = f"col_{uuid.uuid4().hex[:12]}"
    TEMP_STORAGE[file_id] = out_path
    return {
        "downloadUrl": f"/api/download/{file_id}",
        "fileName": out_filename,
        "totalCollected": len(records),
        "status": task.get("status"),
    }


@app.post("/api/collector/verify-gemini/{task_id}")
def verify_collector_gemini(task_id: str, payload: Optional[VerifyGeminiPayload] = None, authorization: Optional[str] = Header(None)):
    """
    On-demand Gemini AI verification for an existing collector task.
    Audits Name, Title, Company, and Location so each column contains only clean, accurate data.
    Regenerates the Excel download file and returns sanitized records.
    """
    task = COLLECTOR_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Collector task not found.")

    records = list(task.get("records", []))
    if not records:
        raise HTTPException(status_code=400, detail="No records collected yet.")

    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    api_key = (payload.geminiApiKey if payload else None) or user_keys.get("gemini_api_key", "") or os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        raise HTTPException(status_code=400, detail="GEMINI_API_KEY is missing. Please configure GEMINI_API_KEY in Platform Settings.")

    cleaned = audit_leads_with_gemini(records, api_key=api_key)
    task["records"] = cleaned
    task["geminiVerified"] = True
    task["progressMessage"] = f"Gemini AI verified and normalized all {len(cleaned)} records."

    # Regenerate downloadable Excel with verified data
    collector = task.get("collector")
    temp_dir = tempfile.mkdtemp()
    out_filename = f"linkedin_profiles_gemini_verified_{int(time.time())}.xlsx"
    out_path = Path(temp_dir) / out_filename

    if collector:
        collector.collected_rows = cleaned
        collector.write_excel(out_path)
    else:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Verified Leads"
        headers = list(cleaned[0].keys())
        ws.append(headers)
        for r in cleaned:
            ws.append([r.get(h, "") for h in headers])
        wb.save(out_path)

    file_id = f"col_{uuid.uuid4().hex[:12]}"
    TEMP_STORAGE[file_id] = out_path
    task["fileId"] = file_id
    task["downloadUrl"] = f"/api/download/{file_id}"
    task["fileName"] = out_filename

    return {
        "status": "ok",
        "message": f"Successfully verified {len(cleaned)} leads with Gemini AI.",
        "records": cleaned,
        "downloadUrl": f"/api/download/{file_id}",
        "fileName": out_filename,
        "geminiVerified": True,
    }


@app.post("/api/collector/verify-records")
def verify_records_gemini(payload: VerifyRecordsPayload, authorization: Optional[str] = Header(None)):
    """Audits arbitrary lead records with Gemini AI and returns sanitized records."""
    records = payload.records
    if not records:
        return {"status": "ok", "records": []}

    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    api_key = payload.geminiApiKey or user_keys.get("gemini_api_key", "") or os.environ.get("GEMINI_API_KEY", "")
    if not api_key:
        raise HTTPException(status_code=400, detail="GEMINI_API_KEY is missing. Please configure GEMINI_API_KEY in Platform Settings.")
    cleaned = audit_leads_with_gemini(records, api_key=api_key)
    return {"status": "ok", "records": cleaned}


@app.post("/api/collector/parse-idea")
def parse_scraping_idea(payload: ParseIdeaPayload, authorization: Optional[str] = Header(None)):
    """
    Parses a user's natural language scraping idea into structured
    keywords, city, state, country, titles, and target count using Gemini AI.
    """
    idea = (payload.idea or "").strip()
    if not idea:
        raise HTTPException(status_code=400, detail="Please provide a description of the data you want to scrape.")

    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    key = (payload.geminiApiKey or user_keys.get("gemini_api_key", "") or os.environ.get("GEMINI_API_KEY", "")).strip()
    try:
        from gemini_query_expander import parse_scraping_idea_with_gemini
    except ImportError:
        from backend.gemini_query_expander import parse_scraping_idea_with_gemini

    result = parse_scraping_idea_with_gemini(idea, api_key=key)
    return {
        "status": "ok",
        **result,
    }


@app.get("/api/collector/events/{task_id}")
async def stream_collector_events(task_id: str):
    """Server-Sent Events stream for live scraping progress."""
    task = COLLECTOR_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Collector task not found.")

    import asyncio

    async def event_generator():
        last_event_idx = 0
        while True:
            events = task.get("events", [])
            while last_event_idx < len(events):
                evt = events[last_event_idx]
                last_event_idx += 1
                yield f"data: {json.dumps(evt)}\n\n"

            if task.get("status") in ("completed", "stopped", "error"):
                yield f"data: {json.dumps({'type': 'finished', 'status': task.get('status'), 'downloadUrl': task.get('downloadUrl')})}\n\n"
                break

            await asyncio.sleep(0.5)

    return StreamingResponse(event_generator(), media_type="text/event-stream")


# --------------------------------------------------------------------------- #
# Social Media Links Scraper Endpoints
# --------------------------------------------------------------------------- #
@app.post("/api/enrich/social-media")
def enrich_social_media(payload: SocialEnrichPayload):
    """
    Synchronous batch social media URL scraper.
    Extracts Facebook, Instagram, LinkedIn, and X/Twitter from company websites.
    """
    records = payload.records
    if not records:
        return {"records": [], "count": 0}

    mode = payload.mode or "website"
    batch_size = payload.batchSize or 5
    delay = payload.delay if payload.delay is not None else 1.0

    scraper = SocialMediaScraper(mode=mode, batch_size=batch_size, delay=delay)
    enriched = scraper.scrape_batch(records)

    return {
        "status": "ok",
        "mode": mode,
        "count": len(enriched),
        "records": enriched,
    }


@app.post("/api/social-media/start")
def start_social_media_task(payload: SocialStartPayload):
    """
    Starts asynchronous background social media scraping task with live streaming.
    """
    input_records = payload.records or []
    if not input_records and payload.websites:
        input_records = [{"Website": w, "Company": w.split("//")[-1].split("/")[0]} for w in payload.websites]

    if not input_records:
        raise HTTPException(status_code=400, detail="At least one record or website is required.")

    task_id = f"soc_{uuid.uuid4().hex[:10]}"
    mode = payload.mode or "website"
    batch_size = payload.batchSize or 5
    delay = payload.delay if payload.delay is not None else 1.0

    scraper = SocialMediaScraper(mode=mode, batch_size=batch_size, delay=delay)

    task_info: Dict[str, Any] = {
        "taskId": task_id,
        "status": "running",
        "target": len(input_records),
        "mode": mode,
        "records": [],
        "events": [],
        "scraper": scraper,
        "downloadUrl": None,
        "fileName": None,
        "error": None,
        "progressMessage": f"Starting social media scraper ({mode} mode) for {len(input_records)} targets...",
    }
    SOCIAL_TASKS[task_id] = task_info

    def run_worker():
        try:
            def on_progress(p: Dict[str, Any]):
                task_info["events"].append(p)
                task_info["progressMessage"] = p.get("stageMessage", "")
                if "record" in p:
                    task_info["records"].append(p["record"])
                elif "records" in p:
                    task_info["records"].extend(p["records"])

            enriched_results = scraper.scrape_batch(input_records, on_progress=on_progress)
            task_info["records"] = enriched_results

            temp_dir = tempfile.mkdtemp()
            out_filename = f"social_links_{mode}_{int(time.time())}.xlsx"
            out_path = Path(temp_dir) / out_filename
            scraper.write_excel(enriched_results, out_path)

            file_id = f"soc_{uuid.uuid4().hex[:12]}"
            TEMP_STORAGE[file_id] = out_path
            task_info["downloadUrl"] = f"/api/download/{file_id}"
            task_info["fileName"] = out_filename
            task_info["status"] = "completed"
            task_info["progressMessage"] = f"Done! Enriched social links for {len(enriched_results)} companies."
        except Exception as e:
            logger.error(f"Error in social media task: {e}\n{traceback.format_exc()}")
            task_info["status"] = "error"
            task_info["error"] = str(e)
            task_info["progressMessage"] = f"Failed: {str(e)}"

    thread = threading.Thread(target=run_worker, daemon=True)
    thread.start()

    return {
        "taskId": task_id,
        "status": "running",
        "target": len(input_records),
        "mode": mode,
    }


@app.get("/api/social-media/status/{task_id}")
def get_social_media_status(task_id: str, from_index: int = 0):
    task = SOCIAL_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Social media task not found.")

    all_records = task["records"]
    new_records = all_records[from_index:] if from_index < len(all_records) else []

    return {
        "taskId": task_id,
        "status": task["status"],
        "target": task["target"],
        "mode": task["mode"],
        "totalCollected": len(all_records),
        "records": all_records,
        "newRecords": new_records,
        "progressMessage": task.get("progressMessage", ""),
        "downloadUrl": task.get("downloadUrl"),
        "fileName": task.get("fileName"),
        "error": task.get("error"),
    }


@app.post("/api/social-media/stop/{task_id}")
def stop_social_media_task(task_id: str):
    task = SOCIAL_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Social media task not found.")

    scraper = task.get("scraper")
    if scraper:
        scraper.stop()

    task["status"] = "stopped"
    task["progressMessage"] = "Stopped by user."

    if not task.get("downloadUrl") and task.get("records"):
        temp_dir = tempfile.mkdtemp()
        out_filename = f"social_links_partial_{int(time.time())}.xlsx"
        out_path = Path(temp_dir) / out_filename
        scraper.write_excel(task["records"], out_path)
        file_id = f"soc_{uuid.uuid4().hex[:12]}"
        TEMP_STORAGE[file_id] = out_path
        task["downloadUrl"] = f"/api/download/{file_id}"
        task["fileName"] = out_filename

    return {
        "taskId": task_id,
        "status": task["status"],
        "totalCollected": len(task["records"]),
        "downloadUrl": task.get("downloadUrl"),
    }


@app.post("/api/social-media/export/{task_id}")
def export_social_media_data(task_id: str):
    task = SOCIAL_TASKS.get(task_id)
    if not task:
        raise HTTPException(status_code=404, detail="Social media task not found.")

    records = task.get("records", [])
    if not records:
        raise HTTPException(status_code=400, detail="No records to export.")

    scraper = task.get("scraper") or SocialMediaScraper()
    temp_dir = tempfile.mkdtemp()
    out_filename = f"social_links_export_{int(time.time())}.xlsx"
    out_path = Path(temp_dir) / out_filename
    scraper.write_excel(records, out_path)

    file_id = f"soc_{uuid.uuid4().hex[:12]}"
    TEMP_STORAGE[file_id] = out_path

    return {
        "downloadUrl": f"/api/download/{file_id}",
        "fileName": out_filename,
        "totalCollected": len(records),
    }


# =====================================================================
# Decision Maker Finder with SerpApi & Serper.dev Dual-Engine Intelligence
# =====================================================================

@app.get("/api/decision-makers/config")
def get_decision_makers_config(authorization: Optional[str] = Header(None)):
    """Returns SerpApi, Serper.dev, and WizLeads configuration status for Decision Maker Finder."""
    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}

    serp_key = (user_keys.get("serpapi_key", "") or os.environ.get("SERPAPI_KEY", "")).strip()
    serp_set = bool(serp_key and not serp_key.startswith("your_"))
    serp_masked = (serp_key[:4] + "..." + serp_key[-4:]) if serp_set and len(serp_key) > 8 else ("configured" if serp_set else "missing")

    serper_key = (user_keys.get("serper_key", "") or os.environ.get("SERPER_API_KEY", "")).strip()
    serper_set = bool(serper_key and not serper_key.startswith("your_"))
    serper_masked = (serper_key[:4] + "..." + serper_key[-4:]) if serper_set and len(serper_key) > 8 else ("configured" if serper_set else "missing")

    wl_key = (user_keys.get("wizleads_api_key", "") or os.environ.get("WIZLEADS_API_KEY", "")).strip()
    wl_set = bool(wl_key and not wl_key.startswith("your_"))
    wl_masked = (wl_key[:4] + "..." + wl_key[-4:]) if wl_set and len(wl_key) > 8 else ("configured" if wl_set else "missing")

    return {
        "status": "ok",
        "hasSerpApiKey": serp_set,
        "serpApiKeyPreview": serp_masked,
        "keyPreview": serp_masked,  # backwards compatibility
        "hasSerperApiKey": serper_set,
        "serperApiKeyPreview": serper_masked,
        "hasWizLeadsKey": wl_set,
        "wizleadsKeyPreview": wl_masked,
        "defaultEngine": user_keys.get("default_engine", "serpapi") if user else "serpapi",
        "supportedEngines": ["serpapi", "serper", "wizleads", "waterfall"],
        "engine": "Multi-Engine (SerpApi / Serper.dev / WizLeads)",
        "user": user["email"] if user else None,
    }


@app.post("/api/decision-makers/config")
def update_decision_makers_config(payload: UpdateDecisionMakerConfigPayload, authorization: Optional[str] = Header(None)):
    """Updates SERPAPI_KEY, SERPER_API_KEY, or WIZLEADS_API_KEY for the authenticated user, and updates runtime environment."""
    user = get_current_user_optional(authorization)
    keys_to_update = {}
    serp_key = (payload.serpapiKey or payload.serpApiKey or "").strip()
    if serp_key:
        keys_to_update["serpapi_key"] = serp_key
        os.environ["SERPAPI_KEY"] = serp_key
    serper_key = (payload.serperKey or payload.serperApiKey or "").strip()
    if serper_key:
        keys_to_update["serper_key"] = serper_key
        os.environ["SERPER_API_KEY"] = serper_key
    wl_key = (payload.wizleadsApiKey or payload.wizleadsKey or "").strip()
    if wl_key:
        keys_to_update["wizleads_api_key"] = wl_key
        os.environ["WIZLEADS_API_KEY"] = wl_key
    if payload.defaultEngine is not None:
        keys_to_update["default_engine"] = payload.defaultEngine.strip()

    if user and keys_to_update:
        database.update_user_keys(user["id"], keys_to_update)

    env_file = ROOT_DIR / ".env"
    if env_file.exists():
        try:
            lines = env_file.read_text(encoding="utf-8").splitlines()
            updated_vars = {}
            if serp_key:
                updated_vars["SERPAPI_KEY"] = serp_key
            if serper_key:
                updated_vars["SERPER_API_KEY"] = serper_key
            if wl_key:
                updated_vars["WIZLEADS_API_KEY"] = wl_key
            for var_name, var_val in updated_vars.items():
                found = False
                new_lines = []
                for line in lines:
                    if line.startswith(f"{var_name}="):
                        new_lines.append(f"{var_name}={var_val}")
                        found = True
                    else:
                        new_lines.append(line)
                if not found:
                    new_lines.append(f"{var_name}={var_val}")
                lines = new_lines
            env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
        except Exception as e:
            logger.warning(f"Could not write .env: {e}")

    msg = f"Decision Maker Finder keys saved for account {user['email']}." if user else "Decision Maker Finder keys saved successfully."
    return {"status": "ok", "message": msg}


@app.post("/api/enrich/decision-makers")
def enrich_decision_makers(payload: DecisionMakerPayload, authorization: Optional[str] = Header(None)):
    """
    Enriches candidate records with verified Decision Maker Name, Position, and LinkedIn.
    Supports selecting between SerpApi, Serper.dev, WizLeads, or Waterfall (Serper/SerpApi + WizLeads).
    """
    records = payload.records
    if not records:
        return {"status": "ok", "results": []}

    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}

    engine = (payload.engine or user_keys.get("default_engine") or "serpapi").lower().strip()

    # Priority: explicit client payload > user_keys > environment
    client_serpapi_key = (payload.serpapiKey or payload.serpApiKey or (payload.apiKey if engine == "serpapi" else None) or "").strip()
    if client_serpapi_key:
        serpapi_key = client_serpapi_key
        if user:
            database.update_user_keys(user["id"], {"serpapi_key": client_serpapi_key})
        os.environ["SERPAPI_KEY"] = client_serpapi_key
    else:
        serpapi_key = (user_keys.get("serpapi_key", "") or os.environ.get("SERPAPI_KEY", "")).strip()

    client_serper_key = (payload.serperKey or payload.serperApiKey or "").strip()
    if client_serper_key:
        serper_key = client_serper_key
        if user:
            database.update_user_keys(user["id"], {"serper_key": client_serper_key})
        os.environ["SERPER_API_KEY"] = client_serper_key
    else:
        serper_key = (user_keys.get("serper_key", "") or os.environ.get("SERPER_API_KEY", "")).strip()

    client_wl_key = (payload.wizleadsApiKey or payload.wizleadsKey or (payload.apiKey if engine == "wizleads" else None) or "").strip()
    if client_wl_key:
        wl_key = client_wl_key
        if user:
            database.update_user_keys(user["id"], {"wizleads_api_key": client_wl_key})
        os.environ["WIZLEADS_API_KEY"] = client_wl_key
    else:
        wl_key = (user_keys.get("wizleads_api_key", "") or os.environ.get("WIZLEADS_API_KEY", "")).strip()

    if engine == "serpapi" and not serpapi_key:
        user_msg = f" for account '{user['email']}'" if user else ""
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "serpapi",
            "message": f"SerpAPI key is missing or unconfigured{user_msg}. Please enter a valid SerpAPI key to proceed.",
            "results": records,
        }
    if engine == "serper" and not serper_key:
        user_msg = f" for account '{user['email']}'" if user else ""
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "serper",
            "message": f"Serper.dev key is missing or unconfigured{user_msg}. Please enter a valid Serper key to proceed.",
            "results": records,
        }
    if engine == "wizleads" and not wl_key:
        user_msg = f" for account '{user['email']}'" if user else ""
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "wizleads",
            "message": f"WizLeads key is missing or unconfigured{user_msg}. Please enter a valid WizLeads API key to proceed.",
            "results": records,
        }
    if engine == "waterfall" and not (serpapi_key or serper_key or wl_key):
        user_msg = f" for account '{user['email']}'" if user else ""
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "wizleads",
            "message": f"No Search/Scraping API key is configured{user_msg}. Please enter a WizLeads, SerpAPI, or Serper key to proceed.",
            "results": records,
        }

    max_queries = payload.maxQueries or 2
    delay = payload.delay if payload.delay is not None else (0.6 if engine == "serper" else 0.5)

    finder = DecisionMakerFinder(serpapi_key=serpapi_key, serper_key=serper_key, wizleads_key=wl_key, engine=engine)
    enriched_results: List[Dict[str, Any]] = []

    for r in records:
        comp_name = (
            r.get("companyName")
            or r.get("Name")
            or r.get("Company")
            or r.get("company")
            or r.get("Company Name")
            or r.get("customFields", {}).get("Name")
            or r.get("customFields", {}).get("Company")
            or r.get("customFields", {}).get("Company Name")
            or r.get("customFields", {}).get("company")
            or ""
        )
        comp_site = (
            r.get("companyWebsite")
            or r.get("Website")
            or r.get("website")
            or r.get("Company URL")
            or r.get("domain")
            or r.get("customFields", {}).get("Website")
            or r.get("customFields", {}).get("Company URL")
            or r.get("customFields", {}).get("website")
            or ""
        )
        comp_li = (
            r.get("companyLinkedinUrl")
            or r.get("Linkedin")
            or r.get("Company Linkedin")
            or r.get("Company LinkedIn")
            or r.get("companyLinkedin")
            or r.get("customFields", {}).get("Linkedin")
            or r.get("customFields", {}).get("Company Linkedin")
            or r.get("customFields", {}).get("Company LinkedIn")
            or ""
        )

        res = finder.find_decision_maker(
            company=str(comp_name).strip(),
            website=str(comp_site).strip(),
            company_li=str(comp_li).strip(),
            api_key=(
                wl_key if engine == "wizleads"
                else (serper_key if engine == "serper" else serpapi_key)
            ),
            max_queries=max_queries,
            engine=engine,
        )

        out_record = dict(r)
        if res.status == "out_of_credits":
            failing_provider = (
                res.evidence.split(":", 1)[1].strip()
                if res.evidence and res.evidence.startswith("CREDIT_LIMIT:")
                else engine
            )
            out_record["enrichmentStatus"] = "out_of_credits"
            out_record["notes"] = f"Paused: {failing_provider.title()} key is out of credits ({res.error_message or 'Credit limit reached'})."
            out_record["confidenceScore"] = 0
            out_record["confidence"] = "none"
            enriched_results.append(out_record)

            # Mark all remaining records as paused out_of_credits
            for rem in records[len(enriched_results):]:
                rem_rec = dict(rem)
                rem_rec["enrichmentStatus"] = "out_of_credits"
                rem_rec["notes"] = f"Paused: {failing_provider.title()} key is out of credits."
                enriched_results.append(rem_rec)

            return {
                "status": "out_of_credits",
                "outOfCredits": True,
                "provider": failing_provider,
                "message": f"{failing_provider.title()} key is out of credits: {res.error_message or 'Credit limit reached'}. Please configure a new key to resume.",
                "results": enriched_results,
            }
        elif res.status == "enriched" and res.decision_maker_name:
            out_record["personName"] = res.decision_maker_name
            out_record["title"] = res.position
            out_record["linkedinUrl"] = res.personal_linkedin_url
            if res.company_website and not out_record.get("companyWebsite"):
                out_record["companyWebsite"] = res.company_website
            if res.company_linkedin_url and not out_record.get("companyLinkedinUrl"):
                out_record["companyLinkedinUrl"] = res.company_linkedin_url
            out_record["confidenceScore"] = res.confidence_score
            out_record["confidence"] = res.confidence
            out_record["enrichmentStatus"] = "enriched"
            out_record["notes"] = res.evidence
            out_record["lastEnrichedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

            # Populate standard columns: Decision Maker Name | Decision Maker Post | Decision Maker Linkedin
            if "customFields" not in out_record or not isinstance(out_record["customFields"], dict):
                out_record["customFields"] = {}
            out_record["customFields"]["Decision Maker Name"] = res.decision_maker_name
            out_record["customFields"]["Decision Maker Post"] = res.position
            out_record["customFields"]["Decision Maker Linkedin"] = res.personal_linkedin_url
            out_record["customFields"]["Decision Maker Confidence"] = res.confidence
        else:
            out_record["enrichmentStatus"] = "error" if res.status == "error" else "not_found"
            out_record["notes"] = res.error_message or res.evidence or "No verified decision maker found."
            out_record["confidenceScore"] = 0
            out_record["confidence"] = "none"

        enriched_results.append(out_record)
        if delay > 0:
            time.sleep(delay)

    return {"status": "ok", "results": enriched_results}


# =====================================================================
# LeadOcean Phone & Email Contact Enricher
# =====================================================================

@app.get("/api/leadocean/debug")
@app.post("/api/leadocean/debug")
def debug_leadocean_endpoint(payload: Optional[Dict[str, Any]] = None, authorization: Optional[str] = Header(None)):
    """Diagnostic tool to inspect live LeadOcean connectivity, headers, status codes, and raw API responses."""
    import requests
    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    payload = payload or {}
    key = (payload.get("apiKey") or user_keys.get("leadocean_api_key") or os.environ.get("LEADOCEAN_API_KEY", "")).strip()

    my_ip = "unknown"
    try:
        my_ip = requests.get("https://api.ipify.org", timeout=5).text.strip()
    except Exception as e:
        my_ip = f"err: {e}"

    # Variation A: standard x-api-key
    var_a = {}
    try:
        r_a = requests.post(
            "https://api.leadocean.io/v1/people/enrich",
            headers={
                "x-api-key": key,
                "Content-Type": "application/json",
            },
            json={
                "linkedin_url": "https://www.linkedin.com/in/satyanadella",
                "reveal_email": True,
                "reveal_phone": True,
            },
            timeout=15,
        )
        var_a = {"status": r_a.status_code, "body": r_a.text[:200]}
    except Exception as e:
        var_a = {"error": str(e)}

    # Variation B: Bearer token
    var_b = {}
    try:
        r_b = requests.post(
            "https://api.leadocean.io/v1/people/enrich",
            headers={
                "Authorization": f"Bearer {key}",
                "Content-Type": "application/json",
            },
            json={
                "linkedin_url": "https://www.linkedin.com/in/satyanadella",
                "reveal_email": True,
                "reveal_phone": True,
            },
            timeout=15,
        )
        var_b = {"status": r_b.status_code, "body": r_b.text[:200]}
    except Exception as e:
        var_b = {"error": str(e)}

    # Variation C: Browser UA
    var_c = {}
    try:
        r_c = requests.post(
            "https://api.leadocean.io/v1/people/enrich",
            headers={
                "x-api-key": key,
                "Content-Type": "application/json",
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
                "Accept": "application/json",
            },
            json={
                "linkedin_url": "https://www.linkedin.com/in/satyanadella",
                "reveal_email": True,
                "reveal_phone": True,
            },
            timeout=15,
        )
        var_c = {"status": r_c.status_code, "body": r_c.text[:200]}
    except Exception as e:
        var_c = {"error": str(e)}

    return {
        "user": user["email"] if user else None,
        "key_preview": (key[:6] + "..." + key[-4:]) if len(key) > 10 else key,
        "key_length": len(key),
        "server_outbound_ip": my_ip,
        "var_a_standard": var_a,
        "var_b_bearer": var_b,
        "var_c_browser": var_c,
    }


@app.get("/api/leadocean/config")
def get_leadocean_config(authorization: Optional[str] = Header(None)):
    """Returns current LeadOcean API and endpoint configuration for authenticated user."""
    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}

    cfg = load_leadocean_config()
    api_key = (user_keys.get("leadocean_api_key", "") or os.environ.get("LEADOCEAN_API_KEY", "")).strip()
    is_set = bool(api_key and not api_key.startswith("your_"))
    masked = (api_key[:4] + "..." + api_key[-4:]) if is_set and len(api_key) > 8 else ("configured" if is_set else "missing")
    url = user_keys.get("leadocean_endpoint") or cfg.get("url", "https://api.leadocean.io/v1/people/enrich")

    return {
        "status": "ok",
        "hasApiKey": is_set,
        "keyPreview": masked,
        "url": url,
        "method": cfg.get("method", "POST"),
        "authName": cfg.get("auth_name", "x-api-key"),
        "engine": "LeadOcean Email & Phone Enricher",
        "user": user["email"] if user else None,
    }


@app.post("/api/leadocean/config")
def update_leadocean_config(payload: UpdateLeadOceanConfigPayload, authorization: Optional[str] = Header(None)):
    """Updates LeadOcean config in user profile, memory, or leadocean_config.json/.env as fallback."""
    user = get_current_user_optional(authorization)
    clean_key = (payload.apiKey or "").strip()
    clean_url = (payload.url or "").strip()
    clean_auth_name = (payload.authName or "").strip()

    if clean_key:
        os.environ["LEADOCEAN_API_KEY"] = clean_key

    if user:
        keys_to_update = {}
        if clean_key:
            keys_to_update["leadocean_api_key"] = clean_key
        if clean_url:
            keys_to_update["leadocean_endpoint"] = clean_url
        database.update_user_keys(user["id"], keys_to_update)

    # Also attempt to persist to disk if possible (non-fatal on read-only/cloud environments)
    try:
        cfg = load_leadocean_config()
        if clean_url:
            cfg["url"] = clean_url
        if clean_auth_name:
            cfg["auth_name"] = clean_auth_name
        cfg_path = ROOT_DIR / "leadocean_config.json"
        with open(cfg_path, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2)
    except Exception as fe:
        logger.warning(f"Could not persist leadocean_config.json: {fe}")

    if clean_key:
        try:
            env_file = ROOT_DIR / ".env"
            lines = []
            if env_file.exists():
                lines = env_file.read_text(encoding="utf-8").splitlines()
            found = False
            new_lines = []
            for line in lines:
                if line.startswith("LEADOCEAN_API_KEY="):
                    new_lines.append(f"LEADOCEAN_API_KEY={clean_key}")
                    found = True
                else:
                    new_lines.append(line)
            if not found:
                new_lines.append(f"LEADOCEAN_API_KEY={clean_key}")
            env_file.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
        except Exception as fe:
            logger.warning(f"Could not persist .env: {fe}")

    msg = f"LeadOcean settings saved for {user['email']}." if user else "LeadOcean settings updated successfully."
    return {"status": "ok", "message": msg}


@app.post("/api/enrich/contacts")
def enrich_contacts(payload: ContactEnrichPayload, authorization: Optional[str] = Header(None)):
    """
    Enriches candidate records with verified Email, Phone, and Enrich Status
    using WizLeads API, LeadOcean API, or a Waterfall combining both.
    """
    records = payload.records
    if not records:
        return {"status": "ok", "results": []}

    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    provider_mode = (payload.provider or "waterfall").lower().strip()

    if payload.apiKey is not None:
        lo_key = payload.apiKey.strip()
        if lo_key and user:
            database.update_user_keys(user["id"], {"leadocean_api_key": lo_key})
        if lo_key:
            os.environ["LEADOCEAN_API_KEY"] = lo_key
    else:
        lo_key = (
            (user_keys.get("leadocean_api_key") or "").strip()
            or os.environ.get("LEADOCEAN_API_KEY", "").strip()
        )

    client_wl_key = (payload.wizleadsApiKey or payload.wizleadsKey or "").strip()
    if client_wl_key:
        wl_key = client_wl_key
        if user:
            database.update_user_keys(user["id"], {"wizleads_api_key": client_wl_key})
        os.environ["WIZLEADS_API_KEY"] = client_wl_key
    else:
        wl_key = (
            (user_keys.get("wizleads_api_key") or "").strip()
            or os.environ.get("WIZLEADS_API_KEY", "").strip()
        )

    delay = payload.delay if payload.delay is not None else 0.3
    overwrite = bool(payload.overwrite)

    # Validate required keys for chosen provider mode
    if provider_mode == "wizleads" and not wl_key:
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "wizleads",
            "message": "WizLeads API key is missing. Please enter your WizLeads API key to begin contact enrichment.",
            "results": [{**dict(r), "enrichmentStatus": "out_of_credits", "notes": "WizLeads API key is missing."} for r in records],
        }
    if provider_mode == "leadocean" and not lo_key:
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "leadocean",
            "message": "LeadOcean API key is missing. Please enter your API key to begin contact enrichment.",
            "results": [
                {
                    **dict(r),
                    "enrichmentStatus": "out_of_credits",
                    "notes": "LeadOcean API key is missing. Please enter your API key to begin.",
                    "customFields": {**(r.get("customFields", {}) or {}), "Enrich Status": "out_of_credits"},
                }
                for r in records
            ],
        }
    if provider_mode == "waterfall" and not wl_key and not lo_key:
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "wizleads",
            "message": "Neither WizLeads nor LeadOcean API key is configured. Please configure WizLeads or LeadOcean in Settings.",
            "results": [{**dict(r), "enrichmentStatus": "out_of_credits", "notes": "Contact API keys missing."} for r in records],
        }

    lo_endpoint = (user_keys.get("leadocean_endpoint") or "").strip() if user else ""
    wl_client = WizLeadsClient(api_key=wl_key) if wl_key else None
    lo_enricher = LeadOceanEnricher(api_key=lo_key, endpoint_url=lo_endpoint or None) if lo_key else None
    serper_k = (user_keys.get("serper_key") or os.environ.get("SERPER_API_KEY", "")).strip()
    serp_k = (user_keys.get("serpapi_key") or os.environ.get("SERPAPI_KEY", "")).strip()
    enriched_results: List[Dict[str, Any]] = []

    for idx, r in enumerate(records):
        existing_email = r.get("email") or r.get("Email") or (r.get("customFields", {}) or {}).get("Email")
        existing_phone = r.get("phone") or r.get("Phone") or (r.get("customFields", {}) or {}).get("Phone")
        if existing_email and existing_phone and not overwrite:
            enriched_results.append(dict(r))
            continue

        person_li = (
            r.get("linkedinUrl")
            or r.get("personalLinkedinUrl")
            or r.get("Decision Maker LinkedIn URL")
            or r.get("Decision Maker Linkedin URL")
            or r.get("Decision Maker Linkedin")
            or r.get("Decision Maker LinkedIn")
            or r.get("decisionMakerLinkedin")
            or r.get("LinkedIn URL")
            or r.get("Linkedin URL")
            or r.get("Profile URL")
            or r.get("linkedin")
            or (r.get("customFields", {}) or {}).get("Decision Maker LinkedIn URL")
            or (r.get("customFields", {}) or {}).get("Decision Maker Linkedin URL")
            or (r.get("customFields", {}) or {}).get("Decision Maker Linkedin")
            or (r.get("customFields", {}) or {}).get("Decision Maker LinkedIn")
            or (r.get("customFields", {}) or {}).get("LinkedIn URL")
            or (r.get("customFields", {}) or {}).get("Linkedin URL")
            or (r.get("customFields", {}) or {}).get("Profile URL")
            or (r.get("customFields", {}) or {}).get("linkedin")
            or ""
        )
        if not person_li:
            for k, v in list(r.items()) + list((r.get("customFields", {}) or {}).items()):
                sv = str(v or "").strip()
                if "linkedin.com/in/" in sv:
                    person_li = sv
                    break

        comp_name = (
            r.get("companyName")
            or r.get("Company Name / Domain")
            or r.get("Company / Domain")
            or r.get("Company Name")
            or r.get("Company")
            or r.get("company")
            or r.get("Name")
            or (r.get("customFields", {}) or {}).get("Company Name / Domain")
            or (r.get("customFields", {}) or {}).get("Company / Domain")
            or (r.get("customFields", {}) or {}).get("Company Name")
            or (r.get("customFields", {}) or {}).get("Company")
            or (r.get("customFields", {}) or {}).get("Name")
            or ""
        )

        comp_site = (
            r.get("companyWebsite")
            or r.get("domain")
            or r.get("Website")
            or r.get("website")
            or r.get("Company URL")
            or r.get("Company Name / Domain")
            or (r.get("customFields", {}) or {}).get("Company Name / Domain")
            or (r.get("customFields", {}) or {}).get("Website")
            or (r.get("customFields", {}) or {}).get("domain")
            or (r.get("customFields", {}) or {}).get("Company URL")
            or ""
        )

        person_name = (
            r.get("personName")
            or r.get("Decision Maker Name")
            or r.get("decision maker name")
            or r.get("decisionMakerName")
            or r.get("Contact Name")
            or r.get("Full Name")
            or r.get("Person Name")
            or r.get("name")
            or (r.get("customFields", {}) or {}).get("Decision Maker Name")
            or (r.get("customFields", {}) or {}).get("decision maker name")
            or (r.get("customFields", {}) or {}).get("Contact Name")
            or (r.get("customFields", {}) or {}).get("Full Name")
            or (r.get("customFields", {}) or {}).get("name")
            or ""
        )

        out_record = dict(r)
        if "customFields" not in out_record or not isinstance(out_record["customFields"], dict):
            out_record["customFields"] = {}

        found_email = str(existing_email or "").strip() if not overwrite else ""
        found_phone = str(existing_phone or "").strip() if not overwrite else ""
        sources_used: List[str] = []
        note_parts: List[str] = []
        wl_credit_err: Optional[WizLeadsCreditError] = None

        # Pre-resolve missing LinkedIn URL or Company Website on cloud deployments using user's API keys
        if not person_li and (person_name or comp_name):
            if serper_k or serp_k:
                try:
                    finder_li = DecisionMakerFinder(serpapi_key=serp_k, serper_key=serper_k, wizleads_key=wl_key, engine="serper" if serper_k else "serpapi")
                    if person_name and comp_name:
                        from decision_maker_finder import serper_search, serp_search, clean_linkedin_url as clean_dm_li
                        q_p = f'site:linkedin.com/in "{person_name}" "{comp_name}"'
                        hits = serper_search(q_p, serper_k, num=5) if serper_k else serp_search(q_p, serp_k, num=5)
                        for h in hits:
                            cand_li = clean_dm_li(h.get("link", ""))
                            if cand_li:
                                person_li = cand_li
                                break
                    if not person_li and comp_name:
                        dm_res = finder_li.find_decision_maker(company=str(comp_name).strip(), website=str(comp_site).strip())
                        if dm_res.personal_linkedin_url:
                            person_li = dm_res.personal_linkedin_url
                            if not person_name and dm_res.decision_maker_name:
                                person_name = dm_res.decision_maker_name
                except Exception:
                    pass

        if (not comp_site or (lo_enricher and not person_li)) and comp_name and wl_client and provider_mode in ("waterfall", "wizleads"):
            try:
                comp_li_hint = (
                    r.get("companyLinkedinUrl")
                    or (r.get("customFields", {}) or {}).get("Company LinkedIn")
                    or ""
                )
                if not comp_site and comp_li_hint:
                    comp_meta = wl_client.enrich_company([str(comp_li_hint).strip()])
                    if comp_meta and isinstance(comp_meta, list):
                        comp_site = str(comp_meta[0].get("website") or "").strip()
                if (not comp_site or (lo_enricher and not person_li)) and person_name:
                    wl_prof = _find_linkedin_via_wizleads(wl_client, str(person_name).strip(), str(comp_name).strip())
                    if wl_prof:
                        if not comp_site and wl_prof.get("Company website"):
                            comp_site = str(wl_prof["Company website"]).strip()
                        if not person_li and wl_prof.get("Profile URL"):
                            person_li = str(wl_prof["Profile URL"]).strip()
                        if wl_prof.get("Email") and not found_email:
                            found_email = str(wl_prof["Email"]).strip()
                            sources_used.append("WizLeads")
            except WizLeadsCreditError as wce:
                wl_credit_err = wce
                if provider_mode == "wizleads" or not lo_enricher:
                    out_record["enrichmentStatus"] = "out_of_credits"
                    out_record["notes"] = wce.message
                    out_record["customFields"]["Enrich Status"] = "out_of_credits"
                    enriched_results.append(out_record)
                    for remaining_rec in records[idx + 1:]:
                        enriched_results.append(dict(remaining_rec))
                    return {
                        "status": "out_of_credits",
                        "outOfCredits": True,
                        "provider": "wizleads",
                        "message": f"WizLeads: {wce.message}",
                        "results": enriched_results,
                    }
            except Exception:
                pass

        # STEP 1: WizLeads Email Finder only (waterfall or wizleads mode — never extracts phone numbers)
        if provider_mode in ("waterfall", "wizleads") and wl_client and not wl_credit_err and not found_email:
            try:
                wl_res = wl_client.enrich_person_contact(
                    name=str(person_name).strip(),
                    website=str(comp_site).strip(),
                    linkedin_url=str(person_li).strip(),
                    want_email=True,
                )
                if wl_res.get("email"):
                    found_email = wl_res["email"]
                    sources_used.append("WizLeads")
                if wl_res.get("notes"):
                    note_parts.append(wl_res["notes"])
            except WizLeadsCreditError as wce:
                wl_credit_err = wce
                # If wizleads-only mode, OR waterfall with no LeadOcean fallback, pause immediately
                if provider_mode == "wizleads" or not lo_enricher:
                    out_record["enrichmentStatus"] = "out_of_credits"
                    out_record["notes"] = wce.message
                    out_record["customFields"]["Enrich Status"] = "out_of_credits"
                    enriched_results.append(out_record)
                    for remaining_rec in records[idx + 1:]:
                        enriched_results.append(dict(remaining_rec))
                    return {
                        "status": "out_of_credits",
                        "outOfCredits": True,
                        "provider": "wizleads",
                        "message": f"WizLeads: {wce.message}",
                        "results": enriched_results,
                    }

        # STEP 2: LeadOcean (leadocean mode OR waterfall for phone numbers + email fallback)
        if provider_mode == "leadocean" or (provider_mode == "waterfall" and lo_enricher and (not found_email or not found_phone)):
            if lo_enricher:
                res = lo_enricher.enrich_single(
                    company=str(comp_name).strip(),
                    website=str(comp_site).strip(),
                    name=str(person_name).strip(),
                    linkedin_url=str(person_li).strip(),
                    api_key=lo_key,
                )

                if res.decision_maker_linkedin and not out_record.get("linkedinUrl"):
                    out_record["linkedinUrl"] = res.decision_maker_linkedin
                    out_record["customFields"]["Decision Maker Linkedin"] = res.decision_maker_linkedin
                    out_record["customFields"]["Decision Maker LinkedIn URL"] = res.decision_maker_linkedin

                if res.decision_maker_name and not out_record.get("personName"):
                    out_record["personName"] = res.decision_maker_name
                    out_record["customFields"]["Decision Maker Name"] = res.decision_maker_name

                if res.email and not found_email:
                    found_email = res.email
                    sources_used.append("LeadOcean")
                if res.phone and not found_phone:
                    found_phone = res.phone
                    if "LeadOcean" not in sources_used:
                        sources_used.append("LeadOcean")

                err_msg = (res.raw_error or res.enrich_status or "").lower()
                is_credit_or_auth_error = (
                    res.enrich_status.startswith("error")
                    and (
                        "credits_required" in err_msg
                        or "auth_failed" in err_msg
                        or "unauthorized" in err_msg
                        or "forbidden" in err_msg
                        or "401" in err_msg
                        or "402" in err_msg
                        or "403" in err_msg
                        or "429" in err_msg
                        or "api_key is missing" in err_msg
                        or any(w in err_msg for w in ["credit", "quota", "balance", "insufficient", "payment", "rate limit", "expired"])
                    )
                )

                if is_credit_or_auth_error:
                    raw_msg = res.raw_error or res.enrich_status or "Key is out of credits or unauthorized (HTTP 401/402)."
                    is_support_contact = "contact support@leadocean.io" in raw_msg.lower() or "unauthorized." in raw_msg.lower()
                    if found_email or found_phone:
                        if found_email:
                            out_record["email"] = found_email
                            out_record["emailStatus"] = "verified"
                            out_record["customFields"]["Email"] = found_email
                        if found_phone:
                            out_record["phone"] = found_phone
                            out_record["phoneType"] = "direct"
                            out_record["customFields"]["Phone"] = found_phone
                    out_record["enrichmentStatus"] = "out_of_credits"
                    out_record["notes"] = raw_msg
                    out_record["customFields"]["Enrich Status"] = "out_of_credits"
                    enriched_results.append(out_record)
                    for remaining_rec in records[idx + 1:]:
                        enriched_results.append(dict(remaining_rec))
                    return {
                        "status": "leadocean_auth_blocked" if is_support_contact else "out_of_credits",
                        "outOfCredits": not is_support_contact,
                        "isIpBlocked": is_support_contact,
                        "provider": "wizleads" if wl_credit_err else "leadocean",
                        "message": (
                            "LeadOcean Cloud Access Restriction: 'Unauthorized. Contact support@leadocean.io for access.' "
                            "Switch provider to 'WizLeads Only (Email ID Only)' above or run on localhost."
                            if is_support_contact
                            else f"LeadOcean: {raw_msg}"
                        ),
                        "detail": raw_msg,
                        "results": enriched_results,
                    }

                if res.raw_error and res.enrich_status in ("skipped_missing_input", "error"):
                    note_parts.append(res.raw_error)

        # If WizLeads failed due to credit/auth error in waterfall and nothing could be enriched, surface WizLeads credit error!
        if wl_credit_err and not found_email and not found_phone:
            out_record["enrichmentStatus"] = "out_of_credits"
            out_record["notes"] = wl_credit_err.message
            out_record["customFields"]["Enrich Status"] = "out_of_credits"
            enriched_results.append(out_record)
            for remaining_rec in records[idx + 1:]:
                enriched_results.append(dict(remaining_rec))
            return {
                "status": "out_of_credits",
                "outOfCredits": True,
                "provider": "wizleads",
                "message": f"WizLeads: {wl_credit_err.message}",
                "results": enriched_results,
            }

        if found_email:
            out_record["email"] = found_email
            out_record["emailStatus"] = "verified"
            out_record["customFields"]["Email"] = found_email
        if found_phone:
            out_record["phone"] = found_phone
            out_record["phoneType"] = "direct"
            out_record["customFields"]["Phone"] = found_phone

        source_label = " + ".join(sources_used) if sources_used else provider_mode.title()
        out_record["customFields"]["Enrich Source"] = source_label

        if found_email or found_phone:
            out_record["enrichmentStatus"] = "enriched"
            out_record["customFields"]["Enrich Status"] = "found"
            out_record["confidenceScore"] = 96
            out_record["lastEnrichedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            out_record["notes"] = f"{source_label} matched: {found_email} {found_phone}".strip()
        else:
            out_record["enrichmentStatus"] = "not_found"
            out_record["customFields"]["Enrich Status"] = "not_found"
            out_record["notes"] = "; ".join(note_parts) or f"No email or phone found via {source_label}."

        enriched_results.append(out_record)
        if delay > 0:
            time.sleep(delay)

    return {"status": "ok", "results": enriched_results}


class WebsiteEnrichmentPayload(BaseModel):
    records: List[Dict[str, Any]]
    geminiApiKey: Optional[str] = None
    wizleadsApiKey: Optional[str] = None
    wizleadsKey: Optional[str] = None
    serpapiKey: Optional[str] = None
    serperKey: Optional[str] = None
    engine: Optional[str] = "waterfall"  # "waterfall" | "wizleads" | "gemini"
    findFounders: Optional[bool] = True


@app.post("/api/enrich/websites")
def enrich_company_websites(payload: WebsiteEnrichmentPayload, authorization: Optional[str] = Header(None)):
    """
    Finds verified canonical corporate website URLs, root domains, company LinkedIn URLs, headquarters,
    industry, headcount, and founder(s) / key leadership using WizLeads Company Search + SerpApi/Serper + Gemini AI.
    """
    records = payload.records
    if not records:
        return {"status": "ok", "results": []}

    user = get_current_user_optional(authorization)
    user_keys = database.get_user_keys(user["id"]) if user else {}
    engine = (payload.engine or "waterfall").lower().strip()

    explicit_gemini = (payload.geminiApiKey or "").strip()
    user_gemini = user_keys.get("gemini_api_key", "").strip() if user else ""
    if user_gemini and (user_gemini.startswith("test_") or user_gemini.startswith("your_")):
        user_gemini = ""
    gemini_key = explicit_gemini or user_gemini or os.environ.get("GEMINI_API_KEY", "").strip()
    if gemini_key.startswith("test_") or gemini_key.startswith("your_"):
        gemini_key = ""

    explicit_wl = (payload.wizleadsApiKey or payload.wizleadsKey or "").strip()
    if explicit_wl and user:
        database.update_user_keys(user["id"], {"wizleads_api_key": explicit_wl})
    if explicit_wl:
        os.environ["WIZLEADS_API_KEY"] = explicit_wl
    wl_key = explicit_wl or (user_keys.get("wizleads_api_key", "") or os.environ.get("WIZLEADS_API_KEY", "")).strip()

    serpapi_key = (payload.serpapiKey or user_keys.get("serpapi_key", "") or os.environ.get("SERPAPI_KEY", "")).strip()
    serper_key = (payload.serperKey or user_keys.get("serper_key", "") or os.environ.get("SERPER_API_KEY", "")).strip()

    if engine == "wizleads" and not wl_key:
        return {
            "status": "out_of_credits",
            "outOfCredits": True,
            "provider": "wizleads",
            "message": "WizLeads API key is missing. Please configure your WizLeads key in Settings or paste it to continue.",
            "results": records,
        }
    if engine == "gemini" and not gemini_key:
        raise HTTPException(
            status_code=400,
            detail="Gemini API Key is required for Gemini mode. Configure Gemini API Key in Settings or switch Engine to WizLeads / Waterfall."
        )
    if engine == "waterfall" and not (wl_key or gemini_key or serpapi_key or serper_key):
        raise HTTPException(
            status_code=400,
            detail="Please configure at least one API key (WizLeads, Gemini, SerpAPI, or Serper) in Settings to run Company Search."
        )

    # Prepare company query list
    companies_data = []
    for idx, r in enumerate(records):
        cname = (
            r.get("companyName")
            or r.get("Name")
            or r.get("Company")
            or r.get("company")
            or r.get("Company Name")
            or (r.get("customFields", {}) or {}).get("Company Name")
            or (r.get("customFields", {}) or {}).get("Name")
            or ""
        )
        comp_li = (
            r.get("companyLinkedinUrl")
            or r.get("Company LinkedIn URL")
            or (r.get("customFields", {}) or {}).get("Company LinkedIn")
            or ""
        )
        location = r.get("city") or r.get("country") or (r.get("customFields", {}) or {}).get("Location") or ""
        companies_data.append({"index": idx, "name": str(cname).strip(), "location": str(location).strip(), "linkedin": str(comp_li).strip()})

    results_map: Dict[int, Dict[str, Any]] = {}

    # PHASE 1: WizLeads Company Enrichment / Company Search (when engine is 'wizleads' or 'waterfall' with wl_key)
    if engine in ("wizleads", "waterfall") and wl_key:
        wl_client = WizLeadsClient(api_key=wl_key)
        for item in companies_data:
            idx = item["index"]
            cname = item["name"]
            comp_li = item["linkedin"]
            loc = item["location"]
            if not cname and not comp_li:
                continue
            try:
                # 1a. If we don't have a company LinkedIn URL yet, try fast SerpApi/Serper company page lookup or WizLeads AI company search
                if not comp_li:
                    if serper_key or serpapi_key:
                        try:
                            from decision_maker_finder import serper_search, serp_search
                            q_li = f'site:linkedin.com/company "{cname}"' + (f" {loc}" if loc else "")
                            hits = serper_search(q_li, serper_key, num=5) if serper_key else serp_search(q_li, serpapi_key, num=5)
                            for h in hits:
                                link = str(h.get("link") or "")
                                if "linkedin.com/company/" in link.lower():
                                    comp_li = link.split("?")[0]
                                    break
                        except Exception:
                            pass

                if not comp_li:
                    # Try AI search for the company
                    q_prompt = f'Company named "{cname}"' + (f" located in {loc}" if loc else "")
                    view = wl_client.ai_search(prompt=q_prompt, title=f"Co: {cname[:40]}", max_wait=50)
                    rlist = view.get("results") or []
                    if rlist:
                        prow = (rlist[-1] or {}).get("preview") or []
                        if prow:
                            norm_c = normalize_wizleads_company_row(prow[0])
                            if norm_c.get("Company LinkedIn URL"):
                                comp_li = norm_c["Company LinkedIn URL"]
                            results_map[idx] = {
                                "website": norm_c.get("Company website", ""),
                                "domain": norm_c.get("Domain", ""),
                                "companyLinkedinUrl": comp_li,
                                "industry": norm_c.get("Industry", ""),
                                "companySize": norm_c.get("Company size", ""),
                                "city": norm_c.get("Headquarters", ""),
                                "country": "",
                                "confidence": 92,
                                "source": "WizLeads Company Search",
                            }

                # 1b. If we have a company LinkedIn URL/username, enrich full company details via /public/enrich/company
                if comp_li:
                    comp_list = wl_client.enrich_company([comp_li])
                    if comp_list:
                        norm_c = normalize_wizleads_company_row(comp_list[0])
                        prev = results_map.get(idx, {})
                        results_map[idx] = {
                            **prev,
                            "website": norm_c.get("Company website") or prev.get("website", ""),
                            "domain": norm_c.get("Domain") or prev.get("domain", ""),
                            "companyLinkedinUrl": norm_c.get("Company LinkedIn URL") or comp_li,
                            "industry": norm_c.get("Industry") or prev.get("industry", ""),
                            "companySize": norm_c.get("Company size") or prev.get("companySize", ""),
                            "city": norm_c.get("Headquarters") or prev.get("city", ""),
                            "confidence": 95,
                            "source": "WizLeads Company Enrichment",
                        }

                # 1c. If findFounders enabled and engine == wizleads (or missing founder), resolve top executive via WizLeads
                if payload.findFounders and not results_map.get(idx, {}).get("founder"):
                    from decision_maker_finder import find_decision_maker_wizleads
                    dm = find_decision_maker_wizleads(
                        company=cname,
                        website=results_map.get(idx, {}).get("website", ""),
                        company_li=results_map.get(idx, {}).get("companyLinkedinUrl", comp_li),
                        api_key=wl_key,
                    )
                    if dm and dm.get("name"):
                        results_map.setdefault(idx, {})
                        results_map[idx]["founder"] = dm["name"]
                        results_map[idx]["founderTitle"] = dm.get("title", "Executive")
                        results_map[idx]["founderLinkedin"] = dm.get("url", "")
            except WizLeadsCreditError as wce:
                if engine == "wizleads" or not gemini_key:
                    return {
                        "status": "out_of_credits",
                        "outOfCredits": True,
                        "provider": "wizleads",
                        "message": f"WizLeads key issue or out of credits: {wce.message}",
                        "results": [
                            {**r, "enrichmentStatus": "out_of_credits", "notes": f"Paused: WizLeads out of credits ({wce.message})"}
                            for r in records
                        ],
                    }
                logger.warning(f"WizLeads website fallback to Gemini due to credit error: {wce}")
                break
            except Exception as we:
                logger.warning(f"WizLeads company search error for {cname}: {we}")

    # PHASE 2: Gemini AI Company Research (when engine is 'gemini' OR waterfall items missing website/founder)
    need_gemini = [
        item for item in companies_data
        if item["index"] not in results_map
        or not results_map[item["index"]].get("website")
        or (payload.findFounders and not results_map[item["index"]].get("founder"))
    ]

    if engine in ("gemini", "waterfall") and gemini_key and need_gemini:
        prompt_items = [
            f"{item['index']}: {item['name']}" + (f" (Location: {item['location']})" if item['location'] else "")
            for item in need_gemini
        ]

        prompt = (
            "You are an enterprise corporate intelligence specialist and website resolution engine.\n"
            "For each numbered company listed below, find their canonical official corporate website and founder(s)/CEO.\n\n"
            "Companies to research:\n"
            + "\n".join(prompt_items) + "\n\n"
            "Return a valid JSON array of objects with the exact schema:\n"
            "[\n"
            "  {\n"
            "    \"index\": 0,\n"
            "    \"website\": \"https://example.com\",\n"
            "    \"domain\": \"example.com\",\n"
            "    \"founder\": \"Full Name of Founder, Co-Founder, or CEO\",\n"
            "    \"founderTitle\": \"Co-Founder & CEO\",\n"
            "    \"founderLinkedin\": \"https://www.linkedin.com/in/... or empty\",\n"
            "    \"industry\": \"Primary Industry (e.g. Enterprise Software, FinTech, Biotechnology)\",\n"
            "    \"city\": \"Headquarters City\",\n"
            "    \"country\": \"Headquarters Country\",\n"
            "    \"confidence\": 95\n"
            "  }\n"
            "]\n"
            "Rules:\n"
            "1. 'website' MUST be the real, canonical official website with https:// prefix (e.g. https://stripe.com).\n"
            "2. 'domain' MUST be the clean root domain (e.g. stripe.com).\n"
            "3. 'founder' MUST be the real human name of the founder, co-founder, or CEO.\n"
            "4. Respond with valid JSON ONLY. No markdown ticks, no preamble.\n"
        )

        raw_response = None
        is_gemini_credit_error = False
        gemini_error_msg = ""
        try:
            raw_response = call_gemini_api(prompt, api_key=gemini_key, timeout=45)
        except GeminiCreditError as ge:
            is_gemini_credit_error = True
            gemini_error_msg = str(ge)
        except Exception as e:
            logger.warning(f"Gemini website research error: {e}")

        if is_gemini_credit_error and (engine == "gemini" or not results_map):
            return {
                "status": "out_of_credits",
                "outOfCredits": True,
                "provider": "gemini",
                "message": f"Google Gemini API key has exceeded its quota or is out of credits: {gemini_error_msg}",
                "results": [
                    {**r, "enrichmentStatus": "out_of_credits", "notes": "Paused: Google Gemini key out of credits / quota exceeded"}
                    for r in records
                ],
            }

        if raw_response:
            try:
                cleaned_json = raw_response.strip()
                if cleaned_json.startswith("```"):
                    cleaned_json = re.sub(r"^```[a-zA-Z]*\n?", "", cleaned_json)
                    cleaned_json = re.sub(r"\n?```$", "", cleaned_json)
                parsed_list = json.loads(cleaned_json)
                if isinstance(parsed_list, list):
                    for obj in parsed_list:
                        idx = obj.get("index")
                        if idx is not None and isinstance(idx, int):
                            prev = results_map.get(idx, {})
                            results_map[idx] = {
                                "website": prev.get("website") or obj.get("website", ""),
                                "domain": prev.get("domain") or obj.get("domain", ""),
                                "companyLinkedinUrl": prev.get("companyLinkedinUrl") or obj.get("companyLinkedinUrl", ""),
                                "founder": prev.get("founder") or obj.get("founder", ""),
                                "founderTitle": prev.get("founderTitle") or obj.get("founderTitle", "Founder & CEO"),
                                "founderLinkedin": prev.get("founderLinkedin") or obj.get("founderLinkedin", ""),
                                "industry": prev.get("industry") or obj.get("industry", ""),
                                "companySize": prev.get("companySize", ""),
                                "city": prev.get("city") or obj.get("city", ""),
                                "country": prev.get("country") or obj.get("country", ""),
                                "confidence": max(int(prev.get("confidence") or 0), int(obj.get("confidence") or 92)),
                                "source": prev.get("source") or "Google Gemini AI",
                            }
            except Exception as pe:
                logger.warning(f"Failed to parse Gemini JSON: {pe}")

    # Build enriched output records
    enriched_results = []
    for idx, r in enumerate(records):
        out = dict(r)
        if "customFields" not in out or not isinstance(out["customFields"], dict):
            out["customFields"] = {}

        data_found = results_map.get(idx)
        if data_found and (data_found.get("website") or data_found.get("companyLinkedinUrl") or data_found.get("founder")):
            site = str(data_found.get("website", "") or "").strip()
            domain = str(data_found.get("domain", "") or "").strip()
            founder = str(data_found.get("founder", "") or "").strip()
            founder_title = str(data_found.get("founderTitle", "Founder & CEO") or "").strip()
            founder_li = str(data_found.get("founderLinkedin", "") or "").strip()
            comp_li = str(data_found.get("companyLinkedinUrl", "") or "").strip()
            ind = str(data_found.get("industry", "") or "").strip()
            csize = str(data_found.get("companySize", "") or "").strip()
            city = str(data_found.get("city", "") or "").strip()
            country = str(data_found.get("country", "") or "").strip()
            conf = data_found.get("confidence", 94)
            src = data_found.get("source", "WizLeads / AI")

            if site and not site.startswith("http://") and not site.startswith("https://"):
                site = f"https://{site}"
            if site and not domain:
                domain = re.sub(r"^https?://(www\.)?", "", site).split("/")[0]

            out["companyWebsite"] = site or out.get("companyWebsite", "")
            out["domain"] = domain or out.get("domain", "")
            if comp_li:
                out["companyLinkedinUrl"] = comp_li
                out["customFields"]["Company LinkedIn"] = comp_li
            if founder:
                out["personName"] = founder
                out["title"] = founder_title
                out["customFields"]["Founder"] = founder
                out["customFields"]["Founder Title"] = founder_title
            if founder_li:
                out["linkedinUrl"] = founder_li
                out["customFields"]["Founder LinkedIn"] = founder_li
            if ind:
                out["industry"] = ind
                out["customFields"]["Industry"] = ind
            if csize:
                out["companySize"] = csize
                out["customFields"]["Company Size"] = csize
            if city:
                out["city"] = city
            if country:
                out["country"] = country

            out["customFields"]["Website"] = out.get("companyWebsite", "")
            out["customFields"]["Domain"] = out.get("domain", "")
            out["confidenceScore"] = conf
            out["enrichmentStatus"] = "enriched"
            out["lastEnrichedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            out["notes"] = f"Verified via {src} (Founder: {founder or 'N/A'})"
        else:
            out["enrichmentStatus"] = "not_found"
            out["confidenceScore"] = 0
            out["notes"] = "No canonical corporate website or company profile verified."

        enriched_results.append(out)

    return {"status": "ok", "results": enriched_results}


if __name__ == "__main__":
    import uvicorn
    port = int(os.environ.get("PORT", 8000))
    host = os.environ.get("HOST", "0.0.0.0")
    uvicorn.run("server:app", host=host, port=port, reload=False)
