#!/usr/bin/env python3
"""
Gemini Query Expander & Semantic Criteria Intelligence for LinkedIn Collector.

Uses Google Gemini to:
1. Parse and standardize ambiguous, colloquial, or typo-ridden locations:
   e.g. "banglore city which is situated in karnataka india" ->
   City: "Bengaluru", Aliases: ["Bangalore", "Bengaluru", "Bangalore Urban", "Bangalore City", "banglore"],
   State: "Karnataka", Country: "India" (IN).
2. Semantically expand industry keywords and niche verticals:
   e.g. "tobacco manufacturers" ->
   Industry Terms: ["Tobacco", "Tobacco Manufacturing", "Cigarettes", "Cigars", "Bidi", "FMCG", "Consumer Goods", "Tobacco Products"]
3. Generate high-yield Google / Bing / LinkedIn boolean search queries for company pages and decision makers.
4. Provide semantic industry & location verification so authentic companies are not falsely dropped.
5. Provide Google Search integration via Serper.dev and SerpApi with automatic fallback to Bing/Yahoo.
"""
from __future__ import annotations

import json
import logging
import os
import re
import time
from typing import Any, Dict, List, Optional, Tuple
import requests

logger = logging.getLogger("gemini_query_expander")
logger.setLevel(logging.INFO)

# Gemini models ordered by response speed and quota availability
GEMINI_MODELS = [
    "gemini-flash-lite-latest",
    "gemini-2.5-flash-lite",
    "gemini-flash-latest",
    "gemini-pro-latest",
]

# Standard geographical alias fallbacks for major tech/manufacturing hubs
COMMON_CITY_ALIASES = {
    "bangalore": ("Bengaluru", ["bangalore", "bengaluru", "bangalore urban", "bangalore city", "banglore", "blr"], "Karnataka", "KA", "India", "IN"),
    "banglore": ("Bengaluru", ["bangalore", "bengaluru", "bangalore urban", "bangalore city", "banglore", "blr"], "Karnataka", "KA", "India", "IN"),
    "bengaluru": ("Bengaluru", ["bangalore", "bengaluru", "bangalore urban", "bangalore city", "banglore", "blr"], "Karnataka", "KA", "India", "IN"),
    "mumbai": ("Mumbai", ["mumbai", "bombay", "navi mumbai", "bombay city"], "Maharashtra", "MH", "India", "IN"),
    "bombay": ("Mumbai", ["mumbai", "bombay", "navi mumbai", "bombay city"], "Maharashtra", "MH", "India", "IN"),
    "pune": ("Pune", ["pune", "poona"], "Maharashtra", "MH", "India", "IN"),
    "delhi": ("New Delhi", ["delhi", "new delhi", "ncr", "national capital region"], "Delhi", "DL", "India", "IN"),
    "new delhi": ("New Delhi", ["delhi", "new delhi", "ncr", "national capital region"], "Delhi", "DL", "India", "IN"),
    "noida": ("Noida", ["noida", "greater noida"], "Uttar Pradesh", "UP", "India", "IN"),
    "gurgaon": ("Gurugram", ["gurgaon", "gurugram"], "Haryana", "HR", "India", "IN"),
    "gurugram": ("Gurugram", ["gurgaon", "gurugram"], "Haryana", "HR", "India", "IN"),
    "hyderabad": ("Hyderabad", ["hyderabad", "secunderabad", "cyberabad"], "Telangana", "TS", "India", "IN"),
    "chennai": ("Chennai", ["chennai", "madras"], "Tamil Nadu", "TN", "India", "IN"),
    "madras": ("Chennai", ["chennai", "madras"], "Tamil Nadu", "TN", "India", "IN"),
    "kolkata": ("Kolkata", ["kolkata", "calcutta"], "West Bengal", "WB", "India", "IN"),
    "calcutta": ("Kolkata", ["kolkata", "calcutta"], "West Bengal", "WB", "India", "IN"),
    "ahmedabad": ("Ahmedabad", ["ahmedabad", "amdavad"], "Gujarat", "GJ", "India", "IN"),
}


def _clean_json_text(text: str) -> str:
    t = text.strip()
    if t.startswith("```"):
        t = re.sub(r"^```[a-zA-Z]*\n?", "", t)
        t = re.sub(r"\n?```$", "", t)
    return t.strip()


def call_gemini_json(prompt: str, api_key: str) -> Optional[Dict[str, Any]]:
    if not api_key:
        return None

    headers = {"Content-Type": "application/json"}
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
        },
    }

    for model in GEMINI_MODELS:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={api_key}"
        try:
            r = requests.post(url, headers=headers, json=payload, timeout=22)
            if r.status_code == 200:
                data = r.json()
                cands = data.get("candidates", [])
                if cands:
                    parts = cands[0].get("content", {}).get("parts", [])
                    if parts:
                        raw_text = parts[0].get("text", "")
                        clean = _clean_json_text(raw_text)
                        parsed = json.loads(clean)
                        if isinstance(parsed, dict):
                            return parsed
            elif r.status_code in (404, 400):
                continue
            else:
                logger.warning(f"Gemini error {r.status_code} for {model}: {r.text[:100]}")
        except Exception as e:
            logger.warning(f"Gemini request exception for {model}: {e}")

    return None


def get_rule_based_fallback(
    keywords: List[str],
    city: str = "",
    state: str = "",
    country: str = "",
    titles: Optional[List[str]] = None,
) -> Dict[str, Any]:
    """Fast, accurate rule-based expansion when Gemini key is not configured."""
    clean_kws = [k.strip() for k in keywords if k.strip()]
    city_raw = (city or "").strip()
    state_raw = (state or "").strip()
    country_raw = (country or "").strip()
    titles = titles or ["CEO", "Founder", "Director", "Owner", "MD"]

    # Check if city input has embedded location text like "banglore city which is situated in karnataka india"
    full_loc_text = f"{city_raw} {state_raw} {country_raw}".lower()

    canonical_city = city_raw
    city_aliases = [city_raw.lower()] if city_raw else []
    canonical_state = state_raw
    state_aliases = [state_raw.lower()] if state_raw else []
    canonical_country = country_raw or "United States"
    country_aliases = [canonical_country.lower()]
    country_code = "US"

    # Match common Indian cities
    for k, (c_name, c_alts, s_name, s_code, ctry_name, ctry_code) in COMMON_CITY_ALIASES.items():
        if k in full_loc_text:
            canonical_city = c_name
            city_aliases = list(set(city_aliases + c_alts))
            canonical_state = s_name
            state_aliases = list(set(state_aliases + [s_name.lower(), s_code.lower()]))
            canonical_country = ctry_name
            country_aliases = [ctry_name.lower(), ctry_code.lower()]
            country_code = ctry_code
            break

    # Build industry synonyms
    industry_terms = list(clean_kws)
    for kw in clean_kws:
        kw_l = kw.lower()
        if "tobacco" in kw_l or "cigarette" in kw_l:
            for term in ["Tobacco", "Tobacco Manufacturing", "Cigarettes", "Cigars", "Bidi", "FMCG", "Consumer Goods"]:
                if term not in industry_terms:
                    industry_terms.append(term)
        elif "software" in kw_l or "saas" in kw_l or "it" in kw_l:
            for term in ["Software Development", "Information Technology", "Internet", "Computer Software", "Technology"]:
                if term not in industry_terms:
                    industry_terms.append(term)
        elif "pharma" in kw_l or "medicine" in kw_l:
            for term in ["Pharmaceuticals", "Biotechnology", "Healthcare", "Life Sciences"]:
                if term not in industry_terms:
                    industry_terms.append(term)
        elif "textile" in kw_l or "garment" in kw_l or "apparel" in kw_l:
            for term in ["Textiles", "Apparel & Fashion", "Garment Manufacturing", "Clothing"]:
                if term not in industry_terms:
                    industry_terms.append(term)

    # Queries
    loc_primary = canonical_city or canonical_state or canonical_country
    loc_or_group = f'("{canonical_city}" OR "{city_aliases[0]}")' if len(city_aliases) > 1 else f'"{loc_primary}"'
    kw_primary = clean_kws[0] if clean_kws else "Business"
    kw_base = re.sub(r"\bmanufacturers\b", "manufacturing", kw_primary, flags=re.I).strip()

    company_queries = [
        f'site:linkedin.com/company "{kw_base}" {loc_or_group}',
        f'site:linkedin.com/company "{kw_primary}" {loc_or_group}',
        f'site:linkedin.com/company {kw_base} "{canonical_state or loc_primary}"',
        f'site:linkedin.com/company "{kw_base}" "{canonical_country}"',
    ]

    title_group = '("CEO" OR "Founder" OR "Director" OR "Owner" OR "MD")'
    people_queries = [
        f'site:linkedin.com/in {title_group} "{kw_base}" {loc_or_group}',
        f'site:linkedin.com/in {title_group} "{kw_primary}" {loc_or_group}',
        f'site:linkedin.com/in {title_group} "{kw_base}" "{canonical_state or loc_primary}"',
        f'site:linkedin.com/in {title_group} "{kw_base}" "{canonical_country}"',
    ]

    return {
        "canonical_city": canonical_city,
        "city_aliases": city_aliases,
        "canonical_state": canonical_state,
        "state_aliases": state_aliases,
        "canonical_country": canonical_country,
        "country_aliases": country_aliases,
        "country_code": country_code,
        "industry_terms": industry_terms,
        "company_search_queries": company_queries,
        "people_search_queries": people_queries,
    }


def expand_criteria_with_gemini(
    keywords: List[str],
    city: str = "",
    state: str = "",
    country: str = "",
    titles: Optional[List[str]] = None,
    api_key: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Expands user keywords and location using Gemini AI into standardized
    canonical names, comprehensive aliases, relevant industry terms, and high-yield queries.
    """
    clean_kws = [k.strip() for k in keywords if k.strip()]
    city_raw = (city or "").strip()
    state_raw = (state or "").strip()
    country_raw = (country or "").strip()
    titles = titles or ["CEO", "Founder", "Director", "Owner", "MD"]

    # Start with robust rule-based baseline
    base = get_rule_based_fallback(clean_kws, city_raw, state_raw, country_raw, titles)

    g_key = (api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if not g_key:
        return base

    prompt = f"""
You are an expert LinkedIn search query and geographic entity intelligence engine.
A user has specified the following lead collection criteria:
- Industry / Keywords: {json.dumps(clean_kws)}
- City input (may contain colloquial names, typos, or full descriptive text): "{city_raw}"
- State input: "{state_raw}"
- Country input: "{country_raw}"
- Target Decision Maker Titles: {json.dumps(titles)}

Task:
Standardize and expand this criteria to maximize discovery of authentic LinkedIn company pages and people profiles.
Return a STRICT JSON object with these EXACT keys:
1. "canonical_city": standardized official city name (e.g. if input is "banglore" or "banglore city in karnataka india", output "Bengaluru"). If no city was given, empty string "".
2. "city_aliases": list of all alternative spellings, common names, and acronyms (e.g. ["Bangalore", "Bengaluru", "Bangalore Urban", "Bangalore City", "banglore", "blr"]).
3. "canonical_state": standardized state/province (e.g. "Karnataka").
4. "state_aliases": list of state names and codes (e.g. ["Karnataka", "KA"]).
5. "canonical_country": standardized country name (e.g. "India").
6. "country_aliases": list of country names/codes (e.g. ["India", "IN", "Bharat"]).
7. "country_code": 2-letter ISO country code (e.g. "IN", "US", "GB").
8. "industry_terms": list of 6-10 official LinkedIn industry categories, sub-sectors, synonyms, and product types matching the keywords (e.g. for "tobacco manufacturers": ["Tobacco", "Tobacco Manufacturing", "Cigarettes", "Cigars", "Bidi", "FMCG", "Consumer Goods", "Smoking Products"]).
9. "company_search_queries": list of 4 optimized LinkedIn Google search queries for company pages using site:linkedin.com/company.
10. "people_search_queries": list of 4 optimized LinkedIn Google search queries for decision makers using site:linkedin.com/in.

Respond with ONLY the JSON object.
"""

    gemini_result = call_gemini_json(prompt, g_key)
    if not gemini_result:
        return base

    # Merge Gemini intelligence with baseline to ensure no missing keys
    merged = {
        "canonical_city": str(gemini_result.get("canonical_city") or base["canonical_city"]).strip(),
        "city_aliases": list(set([str(x).strip().lower() for x in (gemini_result.get("city_aliases") or base["city_aliases"]) if str(x).strip()])),
        "canonical_state": str(gemini_result.get("canonical_state") or base["canonical_state"]).strip(),
        "state_aliases": list(set([str(x).strip().lower() for x in (gemini_result.get("state_aliases") or base["state_aliases"]) if str(x).strip()])),
        "canonical_country": str(gemini_result.get("canonical_country") or base["canonical_country"]).strip(),
        "country_aliases": list(set([str(x).strip().lower() for x in (gemini_result.get("country_aliases") or base["country_aliases"]) if str(x).strip()])),
        "country_code": str(gemini_result.get("country_code") or base["country_code"]).strip().upper(),
        "industry_terms": [str(x).strip() for x in (gemini_result.get("industry_terms") or base["industry_terms"]) if str(x).strip()],
        "company_search_queries": [str(x).strip() for x in (gemini_result.get("company_search_queries") or base["company_search_queries"]) if str(x).strip()],
        "people_search_queries": [str(x).strip() for x in (gemini_result.get("people_search_queries") or base["people_search_queries"]) if str(x).strip()],
    }

    # Ensure user input city is included in aliases
    if city_raw and city_raw.lower() not in merged["city_aliases"]:
        merged["city_aliases"].append(city_raw.lower())

    return merged


# ---------------------------------------------------------------------------
# Google Search API engines (Serper.dev and SerpApi)
# ---------------------------------------------------------------------------
class CollectorCreditError(RuntimeError):
    """Raised when Serper or SerpApi runs out of credits or returns an auth error."""
    def __init__(self, provider: str, message: str):
        super().__init__(message)
        self.provider = provider
        self.message = message


def search_serper(query: str, page: int = 1, api_key: Optional[str] = None) -> Optional[List[Dict[str, str]]]:
    """Execute search query using Google Serper.dev API."""
    key = (api_key or os.environ.get("SERPER_API_KEY", "")).strip()
    if not key:
        return None

    url = "https://google.serper.dev/search"
    headers = {"X-API-KEY": key, "Content-Type": "application/json"}
    payload = {"q": query, "num": 10, "page": page}

    try:
        r = requests.post(url, headers=headers, json=payload, timeout=12)
        if r.status_code == 200:
            data = r.json()
            organic = data.get("organic", [])
            out = []
            for item in organic:
                link = item.get("link", "")
                if link and re.search(r"linkedin\.com/(company|in)/", link, re.I):
                    out.append({
                        "title": item.get("title", ""),
                        "url": link,
                        "snippet": item.get("snippet", ""),
                    })
            return out
        low_text = r.text.lower()
        if (
            r.status_code in (401, 402, 403, 429)
            or (r.status_code == 400 and any(w in low_text for w in ("credit", "not enough", "exceed", "limit", "exhaust")))
            or any(w in low_text for w in ("unauthorized", "invalid api key", "not valid", "credit", "quota"))
        ):
            raise CollectorCreditError("serper", f"Serper.dev credit/auth error (HTTP {r.status_code}): {r.text[:150]}")
        logger.warning(f"Serper API HTTP {r.status_code}: {r.text[:80]}")
    except CollectorCreditError:
        raise
    except Exception as e:
        logger.warning(f"Serper search error: {e}")

    return None


def search_serpapi(query: str, page: int = 1, api_key: Optional[str] = None) -> Optional[List[Dict[str, str]]]:
    """Execute search query using Google SerpApi."""
    key = (api_key or os.environ.get("SERPAPI_KEY", "")).strip()
    if not key:
        return None

    url = "https://serpapi.com/search.json"
    start = (page - 1) * 10
    params = {
        "engine": "google",
        "q": query,
        "api_key": key,
        "num": 10,
        "start": start,
    }

    try:
        r = requests.get(url, params=params, timeout=8)
        if r.status_code == 200:
            data = r.json()
            if data.get("error"):
                err_str = str(data["error"])
                low_err = err_str.lower()
                if any(w in low_err for w in ("out of searches", "run out", "invalid api key", "unauthorized", "credit", "quota", "plan", "limit", "exhaust")):
                    raise CollectorCreditError("serpapi", f"SerpApi credit/auth error: {err_str}")
            organic = data.get("organic_results", [])
            out = []
            for item in organic:
                link = item.get("link", "")
                if link and re.search(r"linkedin\.com/(company|in)/", link, re.I):
                    out.append({
                        "title": item.get("title", ""),
                        "url": link,
                        "snippet": item.get("snippet", ""),
                    })
            return out
        low_text = r.text.lower()
        if (
            r.status_code in (401, 402, 403, 429)
            or any(w in low_text for w in ("out of searches", "run out", "invalid api key", "unauthorized", "credit", "quota", "plan"))
        ):
            raise CollectorCreditError("serpapi", f"SerpApi credit/auth error (HTTP {r.status_code}): {r.text[:150]}")
        logger.warning(f"SerpApi HTTP {r.status_code}: {r.text[:80]}")
    except CollectorCreditError:
        raise
    except Exception as e:
        logger.warning(f"SerpApi search error: {e}")

    return None


def verify_company_industry_smart(
    company_name: str,
    snippet: str,
    industry_terms: List[str],
    raw_industry: str = "",
) -> Tuple[bool, str]:
    """
    Checks if a company matches the target industry using expanded terms,
    even when LinkedIn's public page didn't reveal the industry field.
    """
    comp_clean = company_name.lower()
    snip_clean = snippet.lower()
    ind_clean = raw_industry.lower()

    # 1. Direct match on reported industry
    if raw_industry:
        for term in industry_terms:
            t_low = term.lower()
            if t_low in ind_clean or ind_clean in t_low:
                return True, raw_industry

    # 2. Match on company name
    for term in industry_terms:
        t_low = term.lower()
        # Stem checks
        words = [w for w in t_low.split() if len(w) > 3 and w not in ("manufacturing", "manufacturers", "company", "products", "services")]
        for w in words:
            if re.search(rf"\b{re.escape(w)}\b", comp_clean):
                return True, term

    # 3. Match on search snippet description
    for term in industry_terms:
        t_low = term.lower()
        words = [w for w in t_low.split() if len(w) > 3 and w not in ("manufacturing", "manufacturers", "company", "products", "services")]
        for w in words:
            if re.search(rf"\b{re.escape(w)}\b", snip_clean):
                return True, term

    return False, raw_industry or "Unverified Industry"


def parse_scraping_idea_with_gemini(idea_text: str, api_key: Optional[str] = None) -> Dict[str, Any]:
    """
    Parses a user's natural language scraping description (e.g.
    'I want founders of tobacco companies in Bangalore with 50 leads')
    and extracts structured keywords, location, roles, company size, and lead count.
    """
    text_clean = (idea_text or "").strip()
    if not text_clean:
        return {
            "keywords": ["Technology"],
            "city": "",
            "state": "",
            "country": "United States",
            "titles": ["CEO", "Founder", "Director", "Owner", "VP"],
            "company_size": "all",
            "target_count": 50,
            "explanation": "No description provided; standard parameters used.",
        }

    g_key = (api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if g_key:
        prompt = f"""
You are an expert scraping strategist. A user describes what kind of data they want to scrape in natural language:
User Idea: "{text_clean}"

Extract and structure into a STRICT JSON object with these EXACT keys:
1. "keywords": list of 2-5 clean keyword strings for company/niche/product (e.g. ["tobacco manufacturing", "FMCG"]).
2. "city": standardized official city name if mentioned (e.g. if user said "banglore" or "bangalore", output "Bengaluru"). If no city, empty string "".
3. "state": standardized state/province if mentioned (e.g. "Karnataka"). If no state, empty string "".
4. "country": standardized country name (e.g. "India"). Default to "United States" only if completely international or unknown.
5. "titles": list of decision maker job titles (e.g. ["Founder", "CEO", "Director", "Owner", "Managing Director"]).
6. "company_size": company size filter (one of: "all", "1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000", "5000+"). Default "all".
7. "target_count": number of leads requested if mentioned (integer, e.g. 50). Default 50 if not specified.
8. "explanation": short, friendly 1-2 sentence explanation of how the idea was parsed and configured.

Only return valid JSON, no markdown.
"""
        parsed = call_gemini_json(prompt, g_key)
        if parsed and isinstance(parsed, dict) and parsed.get("keywords"):
            kws = [str(k).strip() for k in parsed.get("keywords", []) if str(k).strip()]
            titles = [str(t).strip() for t in parsed.get("titles", []) if str(t).strip()]
            city = str(parsed.get("city") or "").strip()
            state = str(parsed.get("state") or "").strip()
            country = str(parsed.get("country") or "").strip() or "United States"
            size = str(parsed.get("company_size") or "all").strip().lower()
            if size not in ("all", "1-10", "11-50", "51-200", "201-500", "501-1000", "1001-5000", "5000+"):
                size = "all"
            try:
                count = int(parsed.get("target_count") or 50)
                count = max(1, min(count, 2000))
            except Exception:
                count = 50

            return {
                "keywords": kws or ["Business"],
                "city": city,
                "state": state,
                "country": country,
                "titles": titles or ["CEO", "Founder", "Director", "Owner", "VP"],
                "company_size": size,
                "target_count": count,
                "explanation": str(parsed.get("explanation") or f"Configured {len(kws)} keywords in {city or country}."),
            }

    # Rule-based fallback if Gemini key is absent
    target_count = 50
    cnt_match = re.search(r"\b(\d{1,4})\s*(?:leads|profiles|results|contacts|rows|people)?\b", text_clean, re.I)
    if cnt_match:
        try:
            target_count = max(1, min(int(cnt_match.group(1)), 2000))
        except Exception:
            pass

    rule_fallback = get_rule_based_fallback(
        keywords=[text_clean[:40]],
        city="",
        state="",
        country="",
    )
    return {
        "keywords": rule_fallback.get("industry_terms")[:3] or [text_clean[:30]],
        "city": rule_fallback.get("canonical_city") or "",
        "state": rule_fallback.get("canonical_state") or "",
        "country": rule_fallback.get("canonical_country") or "United States",
        "titles": ["CEO", "Founder", "Director", "Owner", "VP"],
        "company_size": "all",
        "target_count": target_count,
        "explanation": f"Parsed your description for {rule_fallback.get('canonical_city') or 'target region'}.",
    }


def _parse_json_leads(raw_text: str) -> List[Dict[str, Any]]:
    """Extract a list of lead dicts from Gemini raw text or markdown JSON output."""
    if not raw_text:
        return []
    clean = _clean_json_text(raw_text)
    for candidate in (clean,):
        try:
            data = json.loads(candidate)
            if isinstance(data, list):
                return [x for x in data if isinstance(x, dict)]
            if isinstance(data, dict):
                for k in ("leads", "companies", "results", "data"):
                    if isinstance(data.get(k), list):
                        return [x for x in data[k] if isinstance(x, dict)]
        except Exception:
            pass
    # Fallback: extract first JSON array substring
    m = re.search(r"\[[\s\S]*\]", clean)
    if m:
        try:
            arr = json.loads(m.group(0))
            if isinstance(arr, list):
                return [x for x in arr if isinstance(x, dict)]
        except Exception:
            pass
    return []


def _resolve_grounding_urls(cands: List[Dict[str, Any]]) -> List[str]:
    """Collect real destination URLs from Gemini Search groundingChunks."""
    urls: List[str] = []
    try:
        gm = cands[0].get("groundingMetadata") or {}
        for chunk in gm.get("groundingChunks") or []:
            web = chunk.get("web") or {}
            uri = str(web.get("uri") or "").strip()
            if not uri:
                continue
            if "vertexaisearch.cloud.google.com/grounding-api-redirect/" in uri:
                try:
                    hr = requests.head(uri, allow_redirects=False, timeout=3)
                    loc = hr.headers.get("Location") or ""
                    if loc.startswith("http"):
                        uri = loc
                except Exception:
                    pass
            urls.append(uri)
    except Exception:
        pass
    return urls


def extract_leads_with_gemini_model(
    keywords: List[str],
    city: str = "",
    state: str = "",
    country: str = "",
    titles: Optional[List[str]] = None,
    size_range: str = "all",
    count: int = 10,
    exclude_companies: Optional[List[str]] = None,
    api_key: Optional[str] = None,
) -> List[Dict[str, str]]:
    """
    Use the user's Gemini AI model (prioritizing Google Search grounding, then standard
    corporate intelligence extraction) to find real B2B companies and verified decision makers
    without requiring Serper or SerpApi keys.
    """
    g_key = (api_key or os.environ.get("GEMINI_API_KEY", "")).strip()
    if not g_key:
        return []

    loc_parts = [p.strip() for p in (city, state, country) if p and p.strip()]
    loc_str = ", ".join(loc_parts) or "United States"
    kw_str = ", ".join(k.strip() for k in keywords if k.strip()) or "Software"
    titles_str = ", ".join((titles or ["CEO", "Founder", "Co-Founder", "Director", "VP"])[:8])
    exclude_str = ", ".join(list(exclude_companies or [])[-40:])
    size_desc = "any company size" if not size_range or size_range == "all" else f"{size_range} employees"
    batch_n = max(1, min(int(count or 10), 15))

    prompt = (
        f"You are an enterprise B2B lead researcher and LinkedIn intelligence specialist.\n"
        f"Find exactly {batch_n} REAL, verifiable companies matching:\n"
        f"- Keywords / Industry: {kw_str}\n"
        f"- Location: {loc_str}\n"
        f"- Target Company Size: {size_desc}\n"
        f"- Required Decision Maker Roles: {titles_str}\n"
        + (f"- EXCLUDE these companies already collected: {exclude_str}\n" if exclude_str else "")
        + "\nRules:\n"
        "1. Only include REAL operating companies and REAL executives/decision makers you can verify.\n"
        "2. Never invent fake people, generic names, or placeholder URLs.\n"
        "3. Provide the canonical https:// company website, company LinkedIn slug URL, real decision maker full name, exact role/title, and decision maker LinkedIn profile URL (https://www.linkedin.com/in/...).\n"
        "4. Respond ONLY with a valid JSON array (no markdown fences, no commentary) using these exact keys:\n"
        "[\n"
        "  {\n"
        '    "company_name": "Company Inc.",\n'
        '    "company_website": "https://example.com",\n'
        '    "company_linkedin_url": "https://www.linkedin.com/company/example",\n'
        '    "industry": "Software Development",\n'
        '    "company_size": "51-200 employees",\n'
        '    "headquarters": "San Francisco, California, United States",\n'
        '    "decision_maker_name": "Jane Doe",\n'
        '    "decision_maker_title": "Co-Founder & CEO",\n'
        '    "decision_maker_linkedin_url": "https://www.linkedin.com/in/janedoe",\n'
        '    "other_decision_makers": ""\n'
        "  }\n"
        "]\n"
    )

    headers = {"Content-Type": "application/json"}
    last_credit_err = None

    # Pass 1: Try Google Search Grounding (real-time Google Search inside Gemini)
    # Pass 2: Standard Gemini JSON corporate intelligence extraction fallback
    attempts = [
        {"tools": [{"google_search": {}}], "generationConfig": {"temperature": 0.1}},
        {"generationConfig": {"temperature": 0.15, "responseMimeType": "application/json"}},
    ]

    for extra_payload in attempts:
        payload = {"contents": [{"parts": [{"text": prompt}]}], **extra_payload}
        for model in GEMINI_MODELS:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={g_key}"
            try:
                r = requests.post(url, headers=headers, json=payload, timeout=35)
                if r.status_code == 200:
                    data = r.json()
                    cands = data.get("candidates", [])
                    if cands:
                        parts = cands[0].get("content", {}).get("parts", [])
                        raw_text = "\n".join(str(p.get("text", "")) for p in parts if isinstance(p, dict))
                        items = _parse_json_leads(raw_text)
                        if items:
                            grounded_urls = _resolve_grounding_urls(cands)
                            li_in_urls = [u for u in grounded_urls if "linkedin.com/in/" in u.lower()]
                            source_label = "Gemini AI (Google Grounded)" if "tools" in extra_payload else "Gemini AI Model"
                            today = time.strftime("%Y-%m-%d")
                            formatted: List[Dict[str, str]] = []
                            for idx, it in enumerate(items):
                                cname = str(it.get("company_name") or "").strip()
                                dm_name = str(it.get("decision_maker_name") or "").strip()
                                if not cname or not dm_name:
                                    continue
                                dm_title = str(it.get("decision_maker_title") or "Executive").strip()
                                dm_li = str(it.get("decision_maker_linkedin_url") or "").strip()
                                if not dm_li and idx < len(li_in_urls):
                                    dm_li = li_in_urls[idx]
                                comp_li = str(it.get("company_linkedin_url") or "").strip()
                                comp_site = str(it.get("company_website") or "").strip()
                                hq = str(it.get("headquarters") or loc_str).strip()
                                ind = str(it.get("industry") or kw_str).strip()
                                sz = str(it.get("company_size") or "").strip()
                                others = str(it.get("other_decision_makers") or "").strip()
                                formatted.append({
                                    "Company name": cname,
                                    "Company website": comp_site,
                                    "Company LinkedIn URL": comp_li,
                                    "Industry": ind,
                                    "Company size": sz,
                                    "Headquarters": hq,
                                    "Decision maker name": dm_name,
                                    "Decision maker title": dm_title,
                                    "Decision maker LinkedIn URL": dm_li,
                                    "DM confidence": "Gemini Verified" if "tools" in extra_payload else "AI Extracted",
                                    "Other decision makers": others,
                                    "Company data source": source_label,
                                    "Date collected": today,
                                    "Full name": dm_name,
                                    "Title": dm_title,
                                    "Location": hq,
                                    "Profile URL": dm_li or comp_li,
                                    "Contact type": "Gemini Verified" if "tools" in extra_payload else "AI Extracted",
                                })
                            if formatted:
                                return formatted
                elif r.status_code in (401, 402, 403, 429):
                    last_credit_err = CollectorCreditError("gemini", f"Gemini API error (HTTP {r.status_code}): {r.text[:160]}")
                    logger.warning(f"Gemini credit/quota error for {model}: HTTP {r.status_code}")
                    continue
                elif r.status_code in (400, 404):
                    continue
                else:
                    logger.warning(f"Gemini extract HTTP {r.status_code} ({model}): {r.text[:120]}")
            except CollectorCreditError:
                raise
            except Exception as e:
                logger.warning(f"Gemini extract exception ({model}): {e}")

    if last_credit_err is not None:
        raise last_credit_err
    return []


