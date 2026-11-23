"""What a real staging run showed about createTemplate inputs. Shared by the planner (what is testable) and the
generator (which input triggers which answer), so neither guesses a trigger. Add a line when a run finds a new one."""

KNOWN_STAGING_TRIGGERS = '''KNOWN STAGING TRIGGERS (createTemplate on the staging WhatsApp account, each seen in a real run on 2026-10-22):
- Emoji in a button title (for example "👍 Yes"): GenericException code TEMPLATE_BUTTON_CONTAINS_EMOJI, nothing created.
- WHATSAPP_CARD with only a BODY component: GenericException code 0001, "...must have at least one of HEADER, FOOTER,
  or BUTTONS component in addition to BODY" (local validation, Twilio is not called).
- Twilio rejects the content: a quick-reply button title "Café ©" or "Brand™" gives GenericException code 0001,
  "Validation error: the template is not valid. Twilio rejected the template content."
- Messaging 500: a template name with a space and "!" (seen with "Bad Name!") or a quick-reply button title "*" gives
  GenericException code 0001 whose message says the request "failed with status 500". The Overview form keeps "Submit
  template" disabled for both, so the UI cannot send them: mock the CreateTemplate answer with mock_graphql instead (see the prompt rules).
- Accepted, so never an error trigger: an unknown wabaId (the template is created anyway); button titles "Option 1",
  "#1", "Yes!".
- Not reachable on staging: Twilio 401/403/429/5xx or a timeout, and Lambda log levels. Do not write a check for them.
Do not assume Twilio or Meta accept an input this list says they reject.
'''

# Appended to by the reviewed lessons MR.
KNOWN_STAGING_FACTS = '''KNOWN STAGING FACTS (learned from earlier ticket CI runs, reviewed by a person):
'''
