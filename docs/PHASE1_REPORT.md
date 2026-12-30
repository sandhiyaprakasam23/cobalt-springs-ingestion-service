# Phase 1 — Source Data Inspection & Validation Report

**Tenant:** `cobalt-springs`  
**Snapshot date:** `2026-12-23`  
**Generated from:** `scripts/validate_data.py` against all 7 JSON files in `data/`

## 1. Source File Inventory (7 / 7 Present)

| File | Bytes | Records | Notes |
|---|---:|---:|---|
| `data/metadata.json` | 943 | — | API contract: `v1`, Bearer auth, page_size 25, 5 req/sec rate limit |
| `data/recent_claims.json` | 637 | 4 | Informational claims (`A1C-LAB` × 2, `FLU` × 2) |
| `data/members_page_1.json` | 12,378 | 25 | `next_page: /v1/members?page=2` |
| `data/members_page_2.json` | 12,363 | 25 | `next_page: /v1/members?page=3` |
| `data/members_page_3.json` | 12,352 | 25 | `next_page: /v1/members?page=4` |
| `data/members_page_4.json` | 12,382 | 25 | `next_page: /v1/members?page=5` |
| `data/members_page_5.json` | 7,442 | 15 | `next_page: null` (partial final page) |

> **Important count discrepancy:** Although the prompt mentioned 125 records if all 5 pages had 25 records, actual total input member records = **115** (`25 + 25 + 25 + 25 + 15`).

## 2. Actual Member Schema (14 fields, 100% consistent across all 115 rows)

| Field | Observed Python Types | Null Count | Notes |
|---|---|---:|---|
| `member_id` | `str` (115) | 0 | Format `SYN-M-XXXXXX`; 115 unique |
| `first_name` | `str` (115) | 0 | Synthetic PII — never logged |
| `last_name` | `str` (115) | 0 | Synthetic PII — never logged |
| `sex` | `str` (115) | 0 | `F`: 69, `M`: 46 |
| `birth_year` | `int` (115) | 0 | Range `1942`–`1979` |
| `preferred_language` | `str` (115) | 0 | `en`: 78, `es`: 33, `ht`: 3, `vi`: 1 |
| `phone` | `str` (115) | 0 | Preserved verbatim; 5 invalid/empty values flagged |
| `care_manager` | `str` (115) | 0 | 6 care managers (note UTF-8 `ö` in `Engström K.`) |
| `risk_score` | `float` (114), `int` (1) | 0 | Range `0.54`–`4.19`; normalized to `Numeric(10, 4)` |
| `open_gaps` | `list[str]` (115) | 0 | `('CBP', 'GSD')`: 44, `('CBP',)`: 53, `('GSD',)`: 18 |
| `last_contact_at` | `str` (96), `None` (19) | 19 | Mixed timezones (`Z`, `-06:00`, `-05:00`) |
| `last_contact_outcome` | `str` (96), `None` (19) | 19 | `voicemail`: 43, `no_answer`: 21, `reached`: 18, `wrong_number`: 14 |
| `contact_prefs` | `dict` (115) | 0 | Keys: `phone` (bool), `sms` (bool), `do_not_contact` (bool) |
| `deceased_date` | `None` (115) | 115 | Enforced as non-callable whenever populated |

## 3. Data Quality Findings (Preserved Verbatim, Not Silently Repaired)

- **Exact duplicate `member_id`s:** `0` (115 / 115 unique)
- **Claims referencing unknown members:** `0` (all 4 claim `member_id`s exist in member pages: `SYN-M-403409`, `SYN-M-651396`, `SYN-M-117945`, `SYN-M-535651`)
- **Missing/empty required fields:** `1` (`SYN-M-322042` has empty `phone`)
- **Invalid phone values (5 flagged, preserved raw):**
  - `SYN-M-026921` (page 1): `all_zeros` (10 zero digits)
  - `SYN-M-816323` (page 2): `placeholder_text` (non-numeric placeholder)
  - `SYN-M-860906` (page 2): `malformed_format` (7 digits)
  - `SYN-M-322042` (page 4): `empty` (0 chars)
  - `SYN-M-657602` (page 5): `malformed_format` (8 digits)
- **Mixed timestamp timezone offsets in `last_contact_at`:**
  - `UTC (Z)`: 72
  - `-06:00`: 13
  - `-05:00`: 11
  - `null`: 19
  - Invalid timestamps: `0`
  - `last_contact_at` / `last_contact_outcome` null mismatches: `0`
- **Timestamps after snapshot date (`2026-12-23`) — 2 flagged:**
  - `SYN-M-774874` (page 4): `2026-12-29T06:00:00Z` (+6 days)
  - `SYN-M-831870` (page 4): `2026-12-30T06:00:00Z` (+7 days)
- **Contact preferences & opt-out nuance:**
  - `do_not_contact = true` total: **8** (`SYN-M-313672`, `SYN-M-623884`, `SYN-M-485774`, `SYN-M-183635`, `SYN-M-491535`, `SYN-M-079013`, `SYN-M-861078`, `SYN-M-343037`)
  - Critically, **5 of those 8 still have `phone: true`**. `do_not_contact = true` must always override `phone = true`.
  - Missing/malformed consent in current export: `0` (still enforced as non-callable by default in code).
- **Probable / possible near-duplicate member records (different `member_id`s — NOT auto-merged):**
  - `SYN-M-196281` & `SYN-M-919770`: same `last_name`, `birth_year`, `phone`, `open_gaps`, `risk_score`, and identical UTC `last_contact_at` (`-06:00` vs `Z`) across different care managers (`Ito M.` vs `Alvarez R.`).
  - `SYN-M-894063` & `SYN-M-968886`: same `last_name`, `birth_year`, `phone`, `open_gaps`, `risk_score`, `care_manager`, and identical UTC `last_contact_at` (`Z` vs `-05:00`).
  - `SYN-M-217551` & `SYN-M-035014`: same `last_name`, `birth_year`, `phone`, `open_gaps`, `risk_score`, both null `last_contact_at`, across different care managers (`Ito M.` vs `Alvarez R.`).
- **Rejected / quarantined from initial export:** `0` (all 115 members and 4 claims are structurally valid for storage; anomalies are explicitly flagged).
- **Care manager distribution:** `Ito M.` (24), `Alvarez R.` (22), `Engström K.` (20), `Gomez L.` (19), `Jackson D.` (19), `Farouk S.` (11).
- **Claims note:** All 4 claims carry `"note": "informational"`. They are stored verbatim and do **not** automatically close `CBP` or `GSD` care gaps.
