# CareerLens — REST API Catalog & Endpoint Reference (v1.1)

This catalog specifies the REST API endpoints registered across CareerLens's 10 domain modules (`84` route handlers in FastAPI), grounded in the application source code and OpenAPI 3.1 definitions.

---

## 1. Authentication & Security Overview

- **Base URL**: `/api/v1` (or direct `/health` for container probes).
- **Authentication Scheme**: HTTP Bearer JWT tokens in the `Authorization` header:
  ```http
  Authorization: Bearer <access_token>
  ```
- **Token Format**: HMAC-SHA256 (`HS256`) signed JWT with `sub` claim containing user UUID string and `exp` timestamp.
- **Common Error Codes**:
  - `400 Bad Request`: Schema validation error or missing prerequisite data.
  - `401 Unauthorized`: Missing, expired, or invalid JWT Bearer token.
  - `403 Forbidden`: Resource belongs to a different candidate (ownership check failure).
  - `404 Not Found`: Target entity ID does not exist.
  - `422 Unprocessable Content`: Business logic constraint violation (e.g., prohibited state machine transition, inactive opportunity application).
  - `500 Internal Server Error`: Unhandled server-side exception (masked in production).

---

## 2. API Endpoints by Domain

### 2.1. Health & Readiness (`/health`)

#### 1. Root Service Health
- **Endpoint**: `GET /health` (also aliased at `GET /api/v1/health`)
- **Authentication**: None (Public)
- **Purpose**: Container readiness and liveness probe.
- **Response `200 OK`**:
  ```json
  {
    "status": "healthy",
    "version": "0.5.0",
    "timestamp": "2026-10-25T14:00:00Z"
  }
  ```

#### 2. Database & pgvector Health
- **Endpoint**: `GET /health/db` (also aliased at `GET /api/v1/health/db`)
- **Authentication**: None (Public)
- **Purpose**: Verifies active PostgreSQL connection pool and pgvector extension availability.
- **Response `200 OK`**:
  ```json
  {
    "status": "healthy",
    "database": "connected",
    "pgvector": "available",
    "vector_version": "0.8.0"
  }
  ```
- **Response `503 Service Unavailable`**: Database unreachable or vector extension missing.

---

### 2.2. Authentication (`/api/v1/auth`)

#### 3. User Registration
- **Endpoint**: `POST /api/v1/auth/register`
- **Authentication**: None (Public)
- **Purpose**: Creates a new user account with hashed password and returns an initial access token.
- **Request Body (`UserRegister`)**:
  ```json
  {
    "email": "candidate@example.com",
    "password": "SecurePassword123!"
  }
  ```
- **Response `201 Created` (`TokenResponse`)**:
  ```json
  {
    "access_token": "eyJhbGciOiJIUzI1NiIs...",
    "token_type": "bearer",
    "user": {
      "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
      "email": "candidate@example.com",
      "is_active": true,
      "created_at": "2026-10-25T14:00:00Z"
    }
  }
  ```
- **Errors**: `400 Bad Request` if email is already registered or password fails complexity criteria.

#### 4. User Login
- **Endpoint**: `POST /api/v1/auth/login`
- **Authentication**: None (Public)
- **Purpose**: Authenticates credentials and returns a signed JWT access token.
- **Request Body (`UserLogin`)**:
  ```json
  {
    "email": "candidate@example.com",
    "password": "SecurePassword123!"
  }
  ```
- **Response `200 OK` (`TokenResponse`)**: Same schema as registration.
- **Errors**: `401 Unauthorized` for invalid email or password.

#### 5. Current User Profile
- **Endpoint**: `GET /api/v1/auth/me`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns the authenticated user's account details.
- **Response `200 OK` (`UserResponse`)**:
  ```json
  {
    "id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "email": "candidate@example.com",
    "is_active": true,
    "created_at": "2026-10-25T14:00:00Z"
  }
  ```

---

### 2.3. Resumes (`/api/v1/resumes`)

#### 6. Upload & Parse Resume
- **Endpoint**: `POST /api/v1/resumes`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Ingests, parses, and extracts structured entities from a PDF or DOCX resume document.
- **Request (Multipart Form Data)**:
  - `file`: Binary file upload (PDF / DOCX, $\le 10\text{ MB}$).
- **Response `201 Created` (`ResumeExtractionResponse`)**:
  ```json
  {
    "id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
    "candidate_profile_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "file_name": "jane_doe_resume.pdf",
    "parsed_data": {
      "contact_info": { "name": "Jane Doe", "email": "jane@example.com", "phone": "+1-555-0199" },
      "skills": ["Python", "FastAPI", "PostgreSQL", "Docker", "React"],
      "experiences": [
        {
          "company": "Tech Corp",
          "title": "Software Engineer",
          "start_date": "2022-01-01",
          "end_date": "2024-01-01",
          "is_current": false,
          "description": "Backend API development in Python and async microservices."
        }
      ],
      "educations": [
        {
          "institution": "State University",
          "degree": "Bachelor of Science in Computer Science",
          "education_level": "bachelor",
          "graduation_year": 2021
        }
      ]
    },
    "created_at": "2026-10-25T14:00:00Z"
  }
  ```
- **Errors**: `400 Bad Request` (unsupported file type, oversized document), `422 Unprocessable Content` (unparseable / empty text PDF).

#### 7. List Uploaded Resumes
- **Endpoint**: `GET /api/v1/resumes`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Lists all resumes uploaded by the current authenticated candidate.
- **Response `200 OK`**: Array of `ResumeSummaryResponse` items.

#### 8. Retrieve Single Resume
- **Endpoint**: `GET /api/v1/resumes/{resume_id}`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Retrieves full structured JSON extraction payload for a specific resume.
- **Constraints**: Candidate ownership verified (`resume.candidate_profile_id == current_profile.id`).

---

### 2.4. Candidate Profiles (`/api/v1/profiles`)

#### 9. Create Candidate Profile
- **Endpoint**: `POST /api/v1/profiles`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Initializes candidate profile metadata for the authenticated user.
- **Request Body (`CandidateProfileCreate`)**:
  ```json
  {
    "full_name": "Jane Doe",
    "headline": "Full Stack Engineer | Python & React",
    "summary": "Experienced backend developer specializing in FastAPI and scalable PostgreSQL architectures.",
    "location": "San Francisco, CA",
    "open_to_relocation": true,
    "preferred_work_mode": "hybrid",
    "preferred_employment_type": "full_time"
  }
  ```
- **Response `201 Created` (`CandidateProfileResponse`)**

#### 10. Get Current Candidate Profile
- **Endpoint**: `GET /api/v1/profiles/me`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Retrieves the full profile tree for the authenticated user (including nested skills, educations, experiences, projects, and certifications).
- **Response `200 OK` (`CandidateProfileResponse`)**: Complete nested profile hierarchy.
- **Errors**: `404 Not Found` if candidate profile has not yet been initialized.

#### 11. Update Candidate Profile
- **Endpoint**: `PUT /api/v1/profiles/me`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Updates top-level candidate preferences, compensation expectations, or summary text.
- **Request Body (`CandidateProfileUpdate`)**

#### 12. Synchronize Profile from Resume
- **Endpoint**: `POST /api/v1/profiles/me/sync-from-resume/{resume_id}`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Reconciles structured extraction data from a parsed resume into the candidate profile.
- **Constraints**: Resumes must belong to the caller. Automatically deduplicates skills, experiences, and educations.

#### 13–15. Candidate Skills Sub-Resource
- `GET /api/v1/profiles/me/skills`: List all candidate skills.
- `POST /api/v1/profiles/me/skills`: Add skill (`skill_name`, optional `category`, optional `proficiency_level`).
- `DELETE /api/v1/profiles/me/skills/{skill_id}`: Remove skill.

#### 16–19. Candidate Experience Sub-Resource
- `GET /api/v1/profiles/me/experience`: List work experiences.
- `POST /api/v1/profiles/me/experience`: Add work experience (`company_name`, `job_title`, `start_date`, optional `end_date`, `is_current`, `work_mode`, `description`).
- `PUT /api/v1/profiles/me/experience/{experience_id}`: Update work experience.
- `DELETE /api/v1/profiles/me/experience/{experience_id}`: Remove work experience.

#### 20–23. Candidate Education Sub-Resource
- `GET /api/v1/profiles/me/education`: List education records.
- `POST /api/v1/profiles/me/education`: Add education (`institution`, `degree`, `field_of_study`, `education_level`, optional `graduation_year`).
- `PUT /api/v1/profiles/me/education/{education_id}`: Update education record.
- `DELETE /api/v1/profiles/me/education/{education_id}`: Remove education record.

#### 24–27. Candidate Projects Sub-Resource
- `GET /api/v1/profiles/me/projects`: List projects.
- `POST /api/v1/profiles/me/projects`: Add project (`title`, `description`, optional `repo_url`, optional `live_url`, `skills_used`).
- `PUT /api/v1/profiles/me/projects/{project_id}`: Update project record.
- `DELETE /api/v1/profiles/me/projects/{project_id}`: Remove project record.

#### 28–31. Candidate Certifications Sub-Resource
- `GET /api/v1/profiles/me/certifications`: List certifications.
- `POST /api/v1/profiles/me/certifications`: Add certification (`name`, `issuing_organization`, optional `issue_date`, optional `credential_url`).
- `PUT /api/v1/profiles/me/certifications/{certification_id}`: Update certification record.
- `DELETE /api/v1/profiles/me/certifications/{certification_id}`: Remove certification record.

---

### 2.5. Opportunities (`/api/v1/opportunities`)

#### 32. List Opportunities (Search, Filter, Paginate)
- **Endpoint**: `GET /api/v1/opportunities/`
- **Authentication**: None (Public) / Optional User
- **Purpose**: Explores opportunities with multi-attribute filtering, keyword search, and pagination.
- **Query Parameters**:
  - `keyword` (str, optional): Search across title, company name, and description.
  - `work_mode` (`onsite` | `hybrid` | `remote` | `any`, optional).
  - `employment_type` (`full_time` | `part_time` | `contract` | `internship` | `any`, optional).
  - `location` (str, optional): Case-insensitive location filter.
  - `skills` (list[str], optional): Required skills filter.
  - `is_active` (bool, default `true`).
  - `page` (int, default `1`, min `1`).
  - `page_size` (int, default `20`, min `1`, max `100`).
  - `sort_by` (str, default `created_at`).
  - `sort_dir` (`asc` | `desc`, default `desc`).
- **Response `200 OK` (`OpportunityListResponse`)**:
  ```json
  {
    "items": [
      {
        "id": "c1d2e3f4-5678-90ab-cdef-1234567890ab",
        "title": "Senior Backend Engineer",
        "company_name": "CloudScale Inc",
        "location": "Remote",
        "work_mode": "remote",
        "employment_type": "full_time",
        "min_experience_years": 3,
        "required_education_level": "bachelor",
        "required_skills": ["Python", "FastAPI", "PostgreSQL"],
        "preferred_skills": ["Docker", "Kubernetes"],
        "is_active": true,
        "created_at": "2026-10-25T12:00:00Z"
      }
    ],
    "total": 42,
    "page": 1,
    "page_size": 20,
    "total_pages": 3
  }
  ```

#### 33. Retrieve Opportunity Detail
- **Endpoint**: `GET /api/v1/opportunities/{id}`
- **Authentication**: None (Public)
- **Purpose**: Retrieves full opportunity details including structured skill requirements.
- **Response `200 OK` (`OpportunityDetailResponse`)`

#### 34. Ingest Opportunities (Batch CSV / JSON)
- **Endpoint**: `POST /api/v1/opportunities/ingest`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Batch ingests opportunities from JSON payload or CSV multipart file. Automatically extracts skills, normalizes attributes, and computes pgvector embeddings via `all-MiniLM-L6-v2`.
- **Response `200 OK`**:
  ```json
  {
    "total_received": 15,
    "successfully_ingested": 14,
    "duplicates_skipped": 1,
    "errors": []
  }
  ```

---

### 2.6. Semantic Recommendations (`/api/v1/recommendations`)

#### 35. Get Candidate Opportunity Recommendations
- **Endpoint**: `GET /api/v1/recommendations/`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Retrieves semantically ranked opportunities using pgvector approximate nearest neighbor cosine similarity against the candidate's profile summary embedding.
- **Query Parameters**:
  - `limit` (int, default `10`, min `1`, max `50`).
  - `work_mode` (optional filter).
  - `employment_type` (optional filter).
  - `location` (optional filter).
- **Response `200 OK`**: Array of opportunities annotated with `semantic_similarity` score [0.0, 1.0].
- **Errors**:
  - `400 Bad Request`: Candidate profile has empty headline/summary/skills (insufficient text to generate embedding).
  - `404 Not Found`: Candidate profile not found.

---

### 2.7. Hybrid Matching Engine (`/api/v1/matches`)

#### 36. Trigger Single Opportunity Match Evaluation
- **Endpoint**: `POST /api/v1/matches/`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Evaluates candidate against a single opportunity using the 7-factor hybrid matching engine and persists the result idempotently.
- **Request Body (`MatchCreateRequest`)**:
  ```json
  {
    "opportunity_id": "c1d2e3f4-5678-90ab-cdef-1234567890ab"
  }
  ```
- **Response `200 OK` (`MatchResponse`)**:
  ```json
  {
    "id": "98765432-abcd-ef01-2345-6789abcdef01",
    "candidate_profile_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "opportunity_id": "c1d2e3f4-5678-90ab-cdef-1234567890ab",
    "semantic_score": 0.8421,
    "deterministic_score": 0.9125,
    "final_score": 0.8879,
    "eligibility_status": "eligible",
    "eligibility_warnings": null,
    "score_breakdown": {
      "weights": {
        "semantic_similarity": 0.35,
        "skill_overlap": 0.25,
        "experience": 0.15,
        "education": 0.10,
        "location": 0.05,
        "work_mode": 0.05,
        "employment_type": 0.05
      },
      "skill_overlap": { "score": 0.95, "matched_required": ["Python", "FastAPI"], "missing_required": [] },
      "experience": { "score": 1.0, "candidate_total_years": 4.5, "required_min_years": 3.0 },
      "education": { "score": 1.0, "required_level": "bachelor", "candidate_highest_level": "bachelor" },
      "location": { "score": 1.0, "open_to_relocation": true },
      "work_mode": { "score": 1.0, "opportunity_work_mode": "remote", "candidate_preferred_work_mode": "remote" },
      "employment_type": { "score": 1.0, "is_match": true }
    },
    "explanation": {
      "strengths": [
        "Strong skill alignment: matched 3/3 required skills (FastAPI, PostgreSQL, Python)",
        "Experience requirement fully satisfied: candidate possesses 4.5 years (minimum required: 3.0 years)",
        "Education level matches or exceeds target requirement (bachelor)"
      ],
      "gaps": []
    },
    "skill_gap": {
      "matched_required_skills": ["fastapi", "postgresql", "python"],
      "missing_required_skills": [],
      "matched_preferred_skills": ["docker"],
      "missing_preferred_skills": ["kubernetes"]
    },
    "computed_at": "2026-10-25T14:00:00Z"
  }
  ```

#### 37. Evaluate Matches Across Multiple Opportunities (Batch / Discovery)
- **Endpoint**: `POST /api/v1/matches/evaluate`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Evaluates candidate matches against a list of `opportunity_ids` or automatically discovers top matches across active opportunities.
- **Request Body (`MatchEvaluationRequest`)**:
  ```json
  {
    "opportunity_ids": ["c1d2e3f4-5678-90ab-cdef-1234567890ab"],
    "limit": 10
  }
  ```

#### 38. List Persisted Matches for Candidate
- **Endpoint**: `GET /api/v1/matches/`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Retrieves candidate's previously evaluated matches with sorting by `final_score DESC` and filtering by `eligibility_status`.
- **Query Parameters**:
  - `status` (`eligible` | `partial` | `review_required`, optional).
  - `min_score` (float, optional).
  - `page` (int, default `1`).
  - `page_size` (int, default `20`).

#### 39. Retrieve Single Match by Opportunity or Match ID
- **Endpoint**: `GET /api/v1/matches/{identifier}`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Retrieves an existing match evaluation by `opportunity_id` or `match_id`.

---

### 2.8. Application Tracking (`/api/v1/applications`)

#### 40. Create or Save Application
- **Endpoint**: `POST /api/v1/applications/`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Records a new application in `saved` or `applied` status for the candidate.
- **Request Body (`ApplicationCreate`)**:
  ```json
  {
    "opportunity_id": "c1d2e3f4-5678-90ab-cdef-1234567890ab",
    "status": "applied",
    "notes": "Submitted via internal career portal."
  }
  ```
- **Response `201 Created` (`ApplicationResponse`)**:
  ```json
  {
    "id": "78901234-abcd-ef01-2345-6789abcdef01",
    "candidate_profile_id": "3fa85f64-5717-4562-b3fc-2c963f66afa6",
    "opportunity_id": "c1d2e3f4-5678-90ab-cdef-1234567890ab",
    "status": "applied",
    "notes": "Submitted via internal career portal.",
    "applied_at": "2026-10-25T14:00:00Z",
    "created_at": "2026-10-25T14:00:00Z",
    "updated_at": "2026-10-25T14:00:00Z",
    "permitted_next_statuses": ["oa", "interview", "offer", "rejected", "withdrawn"]
  }
  ```
- **Errors**: `404 Not Found` (opportunity missing), `422 Unprocessable Content` (opportunity inactive, or duplicate application already exists).

#### 41. List Tracked Applications
- **Endpoint**: `GET /api/v1/applications/`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Lists tracked applications with stage filtering, keyword search, and pagination.
- **Query Parameters**:
  - `status` (`saved` | `applied` | `oa` | `interview` | `offer` | `rejected` | `withdrawn`, optional).
  - `search` (str, optional): Filter by title or company name.
  - `page` (int, default `1`).
  - `page_size` (int, default `20`).

#### 42. Get Single Application Detail with Audit History
- **Endpoint**: `GET /api/v1/applications/{application_id}`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Retrieves full application details including status transition history timeline.
- **Response `200 OK` (`ApplicationDetailResponse`)**: Includes `status_history` array containing `from_status`, `to_status`, `changed_at`, and `notes`.

#### 43. Update Application Status (Transition Lifecycle)
- **Endpoint**: `PATCH /api/v1/applications/{application_id}/status`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Transitions application to a new lifecycle stage, validates transition against state machine rules, and logs audit trail.
- **Request Body (`ApplicationStatusUpdate`)**:
  ```json
  {
    "status": "interview",
    "notes": "Passed technical assessment. Round 1 scheduled for next Tuesday."
  }
  ```
- **Response `200 OK` (`ApplicationResponse`)**
- **Errors**: `422 Unprocessable Content` if target status transition is prohibited by state machine or application is already in a terminal state (`rejected`, `withdrawn`).

#### 44. Delete Application
- **Endpoint**: `DELETE /api/v1/applications/{application_id}`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Deletes application record and associated audit history.

#### 45. Get Permitted Transition Matrix
- **Endpoint**: `GET /api/v1/applications/transitions`
- **Authentication**: None (Public) / Optional User
- **Purpose**: Returns the static state machine transition mapping for client-side validation and workflow rendering.
- **Response `200 OK`**:
  ```json
  {
    "saved": ["applied", "withdrawn"],
    "applied": ["oa", "interview", "offer", "rejected", "withdrawn"],
    "oa": ["interview", "offer", "rejected", "withdrawn"],
    "interview": ["interview", "offer", "rejected", "withdrawn"],
    "offer": ["rejected", "withdrawn"],
    "rejected": [],
    "withdrawn": []
  }
  ```

---

### 2.9. External Application Autofill (`/api/v1/autofill`, Phase 27.2 & 27.3)

All `/api/v1/autofill/*` endpoints require `Authorization: Bearer <token>`, candidate ownership verification, and `AUTOFILL_ENABLED=true` (`503 Service Unavailable` when disabled). CareerLens never bypasses CAPTCHAs/auth walls and never auto-submits external applications.

#### 46. Prepare Autofill Session
- **Endpoint**: `POST /api/v1/autofill/prepare`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Validates the opportunity's external application URL (HTTPS, ATS allowlist, SSRF DNS/IP check), detects supported ATS provider (`greenhouse` or `lever`), builds a verified candidate payload, and creates or idempotently reuses an active `AutofillSession`.
- **Request Body (`AutofillPrepareRequest`)**:
  ```json
  {
    "opportunity_id": "c1d2e3f4-5678-90ab-cdef-1234567890ab",
    "resume_id": null
  }
  ```
- **Response `201 Created` (`AutofillSessionResponse`)**
- **Errors**: `400 Bad Request` (invalid/SSRF URL or unsupported ATS), `404 Not Found` (profile, opportunity, or resume missing), `422 Unprocessable Content` (inactive opportunity), `503 Service Unavailable` (`AUTOFILL_ENABLED=false`).

#### 47. Inspect External Application Form & Generate Preview
- **Endpoint**: `POST /api/v1/autofill/{session_id}/inspect`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Re-validates the session target URL, opens the ATS page in an isolated Playwright headless Chromium context, detects form fields (`text`, `email`, `tel`, `url`, `number`, `textarea`, `select`, `radio`, `checkbox`, `file`), maps detected fields against verified candidate data, flags uncertain/missing required fields, persists the inspection snapshot, and transitions session status to `candidate_review`.
- **Response `200 OK` (`AutofillPreviewResponse`)**
- **Errors**: `404 Not Found` (session not found or unauthorized), `409 Conflict` (session cancelled, expired, or already submitted), `422 Unprocessable Content` (CAPTCHA/auth wall detected without bypass, or navigation timeout/failure), `503 Service Unavailable` (autofill or Playwright runtime unavailable).

#### 48. Get Autofill Session Details
- **Endpoint**: `GET /api/v1/autofill/{session_id}`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Retrieves the current `AutofillSessionResponse` including any persisted inspection fields, mappings, and preview summary.

#### 49. Get Detected Form Fields
- **Endpoint**: `GET /api/v1/autofill/{session_id}/fields`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `DetectedFieldsResponse` with detected controls, accessible labels, required flags, options, and stable locator strategies.

#### 50. Get Candidate-to-Form Field Mappings
- **Endpoint**: `GET /api/v1/autofill/{session_id}/mappings`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `FieldMappingsResponse` detailing `mappings`, `uncertain_mappings`, `mapped_count`, and `uncertain_count`.

#### 51. Get Missing Required Fields
- **Endpoint**: `GET /api/v1/autofill/{session_id}/missing-fields`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `MissingFieldsResponse` listing required external form fields lacking verified candidate data alongside baseline profile missing disclosures.

#### 52. Get Structured Autofill Preview
- **Endpoint**: `GET /api/v1/autofill/{session_id}/preview`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns the full `AutofillPreviewResponse` combining session metadata, detected fields, mappings, uncertain mappings, missing required fields, and readiness summary.

#### 53. Cancel Autofill Session
- **Endpoint**: `POST /api/v1/autofill/{session_id}/cancel`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Transitions an active autofill session to `cancelled` (`409 Conflict` if already `submitted_verified`).

#### 54. Execute Automated Form Filling (Phase 27.4)
- **Endpoint**: `POST /api/v1/autofill/{session_id}/execute`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Opens the inspected ATS page in an isolated Playwright session, populates verified candidate fields, attaches the authorized candidate resume from `RESUME_UPLOAD_DIR`, verifies populated DOM values, and persists per-field execution telemetry without clicking Submit (`submitted: false`). Handles repeated requests idempotently when `force=false` and blocks concurrent runs with `409 Conflict`.
- **Request Body (`AutofillExecuteRequest`, optional)**:
  ```json
  {
    "overwrite_existing": false,
    "force": false
  }
  ```
- **Response `200 OK` (`AutofillExecutionResponse`)**

#### 55. Get Autofill Execution Status & Results
- **Endpoint**: `GET /api/v1/autofill/{session_id}/execution`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `AutofillExecutionResponse` including status, aggregate counts, resume attachment status, and per-field execution results.

#### 56. Get Per-Field Execution Results
- **Endpoint**: `GET /api/v1/autofill/{session_id}/execution/fields`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `ExecutionFieldResultsResponse` with per-field status (`verified`, `filled`, `skipped_missing_value`, `skipped_uncertain_mapping`, `skipped_existing_value`, `skipped_unsupported`, `failed`), mapping source, and verification flag.

#### 57. Get Aggregate Execution Summary
- **Endpoint**: `GET /api/v1/autofill/{session_id}/execution/summary`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `ExecutionSummaryResponse` with total detected, filled, verified, skipped, failed counts, and resume attachment status.

#### 58. Get Application & Screening Questions (Phase 27.5)
- **Endpoint**: `GET /api/v1/autofill/{session_id}/questions`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `ApplicationQuestionsResponse` with classified application/screening questions (`text`, `long_answer`, `yes_no`, `single_choice`, `multiple_choice`, `numeric`, `date`), categories, verified suggestions, candidate answers, and review summary counts.

#### 59. Get Verified Suggested Answers (Phase 27.5)
- **Endpoint**: `GET /api/v1/autofill/{session_id}/suggested-answers`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `SuggestedAnswersResponse` containing verified candidate-profile/resume answer suggestions and uncertainty markers without fabricating personal, compensation, work-authorization, or relocation answers.

#### 60. Save Candidate Application Answers (Draft)
- **Endpoint**: `POST /api/v1/autofill/{session_id}/answers`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Validates and saves a batch of candidate-provided or edited answers (`SaveAnswersRequest`) to the autofill session draft (`submitted: false`).
- **Errors**: `404 Not Found`, `409 Conflict` (cancelled, expired, submitted, or uninspected session), `422 Unprocessable Content` (required answer missing, invalid format/date/numeric/option).

#### 61. Update Single Candidate Answer (Draft)
- **Endpoint**: `PUT /api/v1/autofill/{session_id}/answers/{field_key}`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Validates and updates a single question's answer and confirmation state (`UpdateSingleAnswerRequest`) without triggering external submission.

#### 62. Confirm Reviewed Application Answers
- **Endpoint**: `POST /api/v1/autofill/{session_id}/answers/confirm`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Confirms specified answered questions or all answered questions (`ConfirmAnswersRequest`) after verifying required questions are answered, keeping `submitted: false` until explicit submission confirmation.

#### 63. Get Candidate Review Summary
- **Endpoint**: `GET /api/v1/autofill/{session_id}/review`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `ReviewSummaryResponse` containing the full saved review draft, question states, unanswered required questions list, readiness flags, and explicit non-submission notice.

#### 64. Validate Final Submission Readiness (Phase 27.6)
- **Endpoint**: `GET /api/v1/autofill/{session_id}/readiness`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Evaluates mandatory submission preconditions (`session_ownership`, `not_already_submitted`, `session_active_state`, `no_duplicate_application`, `ats_url_valid`, `form_inspected`, `required_fields_populated`, `required_resume_attached`, `required_questions_answered`, `required_questions_confirmed`, `no_unresolved_uncertain_mappings`, `no_missing_required_fields`) and returns `SubmissionReadinessResponse`.

#### 65. Get Final Application Review Screen
- **Endpoint**: `GET /api/v1/autofill/{session_id}/final-review`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `FinalReviewResponse` combining employer company/job title, destination URL, explicit external submission warning, sanitized candidate summary, resume attachment status, required fields checklist, screening answers, readiness gates, and active confirmation state.

#### 66. Explicitly Confirm Final Application Submission
- **Endpoint**: `POST /api/v1/autofill/{session_id}/confirm-submission`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Validates `acknowledge_external_submission` & `reviewed_summary_acknowledged` (`ConfirmSubmissionRequest`), verifies readiness gates, binds a SHA-256 readiness fingerprint and expiring `confirmation_id` to the user & session, rejects duplicate confirmations (`409 Conflict`), and transitions session status to `awaiting_confirmation`.

#### 67. Submit Confirmed External Application & Verify Outcome
- **Endpoint**: `POST /api/v1/autofill/{session_id}/submit`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Enforces server-side confirmation validation and concurrency locking (`409 Conflict` when already submitted, uncertain, or in progress), re-validates destination URL, applies verified profile & confirmed screening answers plus authorized resume in `SecureBrowserSession`, activates the verified ATS Submit button (never bypassing CAPTCHA/auth), verifies confirmation evidence (`submitted_verified`, `submission_failed`, `verification_pending`, `manual_intervention_required`, `submission_unknown`), and updates internal `Application` tracking strictly on verified confirmation.

#### 68. Get Submission Status
- **Endpoint**: `GET /api/v1/autofill/{session_id}/submission`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `SubmissionResultResponse` containing granular `verification_status`, confirmation reference, confirmation URL, evidence, errors, and retry eligibility.

#### 69. Get Submission Verification & Tracking Link
- **Endpoint**: `GET /api/v1/autofill/{session_id}/verification`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `SubmissionVerificationResponse` detailing verified confirmation evidence and linked internal `application_id` created/updated after verified submission.

---

### 2.10. Phase 34 Guided Browser-Free Application Preparation Endpoints (`/api/v1/autofill`)

#### 70. Get Autofill Runtime Capabilities
- **Endpoint**: `GET /api/v1/autofill/capabilities`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Reports runtime availability of Playwright browser automation (`autofill_enabled`, `browser_automation_available`, `manual_preparation_available`, `supported_ats_providers`, `allowed_ats_domains`, and human-readable reason) without launching Chromium.

#### 71. List Active Preparation / Autofill Sessions
- **Endpoint**: `GET /api/v1/autofill/sessions`
- **Authentication**: Required (`Bearer <token>`)
- **Query Params**: Optional `opportunity_id`, `include_terminal` (`false` by default)
- **Purpose**: Returns active non-expired sessions owned by the authenticated user so unfinished preparation workflows can be resumed reliably.

#### 72. Prepare Browser-Free Application Packet
- **Endpoint**: `POST /api/v1/autofill/prepare-packet`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Works even when `AUTOFILL_ENABLED=false` (e.g. 512 MB production hosts) and across public non-ATS job boards. Validates external URLs safely (rejecting localhost, private IPs, and unsupported schemes), computes verified candidate payloads and mandatory field gaps without fabricating values, creates or resumes an `AutofillSession`, and optionally bookmarks a single `saved` `Application` draft (never `applied`).

#### 73. Save Guided Preparation Answers & Notes
- **Endpoint**: `PUT /api/v1/autofill/{session_id}/preparation-answers`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Persists candidate-supplied field answers and preparation notes into the `AutofillSession` (`candidate_review` state), re-evaluates remaining missing mandatory fields, and enforces strict ownership and cancellation guards (`404` / `409`).

---

### 2.11. Phase 36 Single-Opportunity Automated Application Endpoints (`/api/v1/autofill`)

#### 74. Start or Resume Single-Opportunity Application Workflow
- **Endpoint**: `POST /api/v1/autofill/apply`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Enforces one active external application at a time (`409 Conflict` if another non-terminal `AutofillSession` exists for a different opportunity). Opens/inspects the target portal (`greenhouse`, `lever`, or `direct_career`) via the configured standalone Playwright `browser_worker` (or falls back cleanly to guided manual packet preparation on 512 MB hosts), fills verified candidate profile fields & authorized resume without clicking Submit, identifies missing answers, and ensures an independent `saved` `Application` tracking record.

#### 75. Apply Missing Candidate Answers Without Auto-Submitting
- **Endpoint**: `POST /api/v1/autofill/{session_id}/apply-answers`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Validates and saves candidate-supplied screening/missing field answers (`SingleApplicationAnswersRequest`), forwards verified answers to the standalone browser worker to populate live fields without submitting, resets any stale `verification_pending` / `submission_failed` sub-state back to `pending`, and transitions to `ready_for_review`.

#### 76. Verify Post-Submit Employer Confirmation
- **Endpoint**: `POST /api/v1/autofill/{session_id}/verify-portal-submission`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: After the user explicitly clicks Submit on the employer portal, inspects the live worker page for reliable employer confirmation evidence. Only `submitted_verified` closes the active lock and transitions the linked `Application` from `saved` to `applied`; `verification_pending`, `submission_failed`, and `submission_unknown` never falsely report `applied`.

#### 77. Poll Single-Opportunity Session State
- **Endpoint**: `GET /api/v1/autofill/{session_id}/state`
- **Authentication**: Required (`Bearer <token>`)
- **Purpose**: Returns `SingleApplicationStateResponse` with latest session stage, detected fields, answers, execution telemetry, and outbound worker job progress (`worker_job_id`, `worker_job_status`, `worker_mode`), reclaiming any stale verification leases safely.

---

### 2.12. Phase 37 Outbound Worker-Polling Bridge Endpoints (`/api/v1/worker-bridge`)

#### 78. Worker Registration & Presence Heartbeat
- **Endpoint**: `POST /api/v1/worker-bridge/heartbeat`
- **Authentication**: Required (`Bearer <AUTOFILL_WORKER_SECRET>`, separate from user JWTs; fails `503` if unconfigured)
- **Purpose**: Registers or refreshes an outbound laptop browser worker heartbeat (`worker_name`, `status`, `active_session_id`, `capabilities`) and returns `poll_after_seconds`.

#### 79. Atomic Worker Job Claim
- **Endpoint**: `POST /api/v1/worker-bridge/jobs/claim`
- **Authentication**: Required (`Bearer <AUTOFILL_WORKER_SECRET>`)
- **Purpose**: Uses PostgreSQL `SELECT ... FOR UPDATE SKIP LOCKED` to atomically claim at most one non-expired queued job under a rotating `lease_token`, enforcing single active application isolation per worker and retrieving authorized resume/fields strictly at claim time. Returns HTTP `200` with `{"job": null}` when no eligible job exists.

#### 80. Renew Active Worker Job Lease
- **Endpoint**: `POST /api/v1/worker-bridge/jobs/{job_id}/heartbeat`
- **Authentication**: Required (`Bearer <AUTOFILL_WORKER_SECRET>`)
- **Purpose**: Extends `lease_expires_at` cleanly while Playwright holds/populates a tab; verifies `lease_token` fencing and returns `should_abort: true` if the user cancelled the session.

#### 81. Deliver Fenced Worker Execution or Verification Outcome
- **Endpoint**: `POST /api/v1/worker-bridge/jobs/{job_id}/result`
- **Authentication**: Required (`Bearer <AUTOFILL_WORKER_SECRET>`)
- **Purpose**: Atomically verifies active `lease_token` + expiry (`409 Conflict` for stale workers), updates `AutofillSession` state, triggers automatic `fill_portal` after `inspect_portal`, and upgrades `Application` to `applied` strictly on verified employer confirmation.
