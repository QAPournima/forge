<!-- HUMAN_PRD_START -->
# [FORGE] {{feature_title}} ({{qh_id}})

| Metadata | Value |
| :--- | :--- |
| **Status** | `{{prd_status}}` *(DRAFT / APPROVED / VERIFIED)* |
| **Spec / Source** | {{spec_reference}} |
| **Requester** | {{requester}} |
| **Approved By** | {{approver}} |
| **Approval Timestamp** | {{approved_at}} |
| **Live FORGE Run** | {{public_url}}/r/{{qh_id}} |

---

## 1. Problem Statement & Objective
{{problem_statement}}

**Success Metrics:**
{{success_metrics}}

---

## 2. Target Users & User Journeys
**Target Personas:** {{target_users}}

### Primary Flow
{{primary_user_flow}}

### Edge Cases & Error States
{{edge_cases_and_errors}}

---

## 3. Scope & Non-Goals
### In Scope
{{in_scope_list}}

### Out of Scope (Non-Goals)
{{out_of_scope_list}}

---

## 4. Functional & UI Requirements
{{functional_requirements}}

---

## 5. Open Questions & AI Assumptions
> *Reviewers: Edit any section above directly in Confluence before clicking **Approve PRD** in Slack. FORGE will re-read your latest edits.*

{{open_questions_table}}

---

## 6. Post-QA PRD Cross-Verification & Sign-Off
*(Populated automatically by FORGE after sequential MRs and QA validation complete)*

| AC ID | Requirement Summary | Ticket / MR | QA Scenario | Result |
| :--- | :--- | :--- | :--- | :--- |
{{signoff_matrix_rows}}

**Final Sign-Off Verdict:** `{{final_verdict}}`
<!-- HUMAN_PRD_END -->

---

<!-- AI_SPEC_START -->
```yaml
ai_execution_spec:
  qh_id: "{{qh_id}}"
  spec_reference: "{{spec_reference}}"
  target_repo: "{{target_repo}}"
  base_branch: "{{base_branch}}"

  routing:
    platform: "{{platform}}" # web | mobile | fullstack
    test_runners:
      - "{{test_runner}}"   # playwright | appium

  architecture_and_scope:
    affected_services:
      - "{{service_name}}"
    target_paths:
      - "{{target_path_1}}"
    restricted_paths:
      - ".env"
      - "state/"

  data_and_api_contracts:
    endpoints:
      - method: "{{http_method}}"
        path: "{{api_path}}"
        request_schema: "{{request_schema}}"
        response_schema: "{{response_schema}}"
    schema_changes: "{{db_or_state_changes}}"

  ticket_slicing_plan:
    sequence_order:
      - step: 1
        layer: "data_or_provider"
        goal: "{{step_1_goal}}"
      - step: 2
        layer: "backend_or_orchestrator"
        goal: "{{step_2_goal}}"
      - step: 3
        layer: "ui_or_integration"
        goal: "{{step_3_goal}}"

  acceptance_criteria:
    - id: "AC-1"
      description: "{{ac_1_description}}"
      verification_type: "automated" # unit | playwright | appium
      expected_assertion: "{{ac_1_assertion}}"
    - id: "AC-2"
      description: "{{ac_2_description}}"
      verification_type: "automated"
      expected_assertion: "{{ac_2_assertion}}"

  guardrails:
    max_fix_retries_per_ticket: 5
    require_clean_linter: true
    allow_test_deletion: false
```
<!-- AI_SPEC_END -->
