"""AI-assisted suggestion layer (Google Gemini).

A SECOND matching strategy, layered on top of the keyword matcher in
maintenance_historical.py. It exists because we measured the keyword matcher's
blind spot: it only fires when the reporter phrases the problem the same way
the knowledge base does. Real reporters do not.

    "Laptop dies instantly when unplugged"  -> keyword score 0.33  (no match)
                                            -> but it IS the battery entry

Measured on 7 probes (6 real gap cases + 1 control that must be declined):
keyword matcher 1/7, Gemini 7/7.

Design rules, in order of importance:

  1. NEVER runs automatically. It is a button, never part of create(). A ticket
     must always be submittable in the time it takes to write a database row,
     with no network in the path.
  2. ANY failure is silent and non-fatal. No key, no SDK, no network, rate
     limit, bad JSON, timeout -- every one falls back to the normal flow with a
     readable message. The module must behave exactly as it does today when
     this layer is off or broken.
  3. It only ever ADDS matches. It runs on tickets the keyword matcher already
     gave up on, so it cannot regress a path that works.

WHY THIS MODEL: gemini-3.1-flash-lite was picked on measurements, not on the
name. Larger models returned 503 (high demand) and 429 (free-tier rate limit)
mid-run, and gemini-flash-lite-latest scored a correct match at only 0.40
confidence -- below our threshold, so we would have thrown a good match away.
The model is a config parameter; change it in System Parameters, not here.
"""
import json
import logging

from odoo import api, models

_logger = logging.getLogger(__name__)

# Soft import: the module must install and run perfectly well without the SDK.
# Deliberately NOT declared in the manifest's external_dependencies -- that
# would make the whole module refuse to install when the SDK is absent, which
# would be exactly backwards for an optional feature.
try:
    from google import genai
except ImportError:  # pragma: no cover
    genai = None
    _logger.info(
        "maintenance_support: the 'google-genai' package is not installed. "
        "AI suggestions are unavailable; keyword matching is unaffected."
    )

# ---------------------------------------------------------------------------
# Configuration keys (Settings > Technical > System Parameters)
# ---------------------------------------------------------------------------
PARAM_API_KEY = 'maintenance_support.gemini_api_key'
PARAM_ENABLED = 'maintenance_support.ai_enabled'
PARAM_MODEL = 'maintenance_support.ai_model'

DEFAULT_MODEL = 'models/gemini-3.1-flash-lite'

# Hard ceiling on the API call, in milliseconds (what the SDK expects).
# A demo must never hang on a spinner: if the network is slow we give up and
# fall back to auto-assign. Measured latency is ~1.2s, so 15s is generous.
REQUEST_TIMEOUT_MS = 15000

# The model reports its own confidence. Below this we treat it as no match --
# a confident wrong suggestion costs a technician more time than no suggestion.
# Measured separation on our probes: correct matches scored 0.75-0.95, the
# control (nothing genuinely fits) scored 0.0.
AI_CONFIDENCE_THRESHOLD = 0.6

SYSTEM_PROMPT = """You match a maintenance ticket to a known solved problem from a knowledge base.

Return matched_id only when the entry genuinely describes the same underlying
fault, even if the wording is completely different -- a reporter saying "dies
instantly when unplugged" is describing a battery that no longer holds charge.

If nothing genuinely fits, return null for matched_id. A wrong suggestion sends
a technician down the wrong path and is worse than no suggestion at all.

Keep the reasoning to one sentence: a technician reads it to decide whether to
trust the match."""

# Structured output guarantees the response parses. No regex, no retry loop,
# no "the model wrapped it in markdown this time" class of bug.
RESPONSE_SCHEMA = {
    'type': 'object',
    'properties': {
        'matched_id': {
            'type': 'integer',
            'nullable': True,
            'description': 'id of the best matching entry, or null if none genuinely fits',
        },
        'confidence': {
            'type': 'number',
            'description': 'confidence between 0.0 and 1.0',
        },
        'reasoning': {
            'type': 'string',
            'description': 'one sentence explaining the match, shown to the technician',
        },
    },
    'required': ['matched_id', 'confidence', 'reasoning'],
}


class MaintenanceHistoricalAI(models.Model):
    """Adds the AI strategy alongside the keyword strategy on the same model.

    Same model, separate file: Rua owns the keyword matcher in
    maintenance_historical.py and this layer never touches it.
    """
    _inherit = 'maintenance.historical'

    # ------------------------------------------------------------------
    # Availability
    # ------------------------------------------------------------------
    @api.model
    def _ai_get_config(self):
        """Return (api_key, model) or (None, reason) when unavailable.

        Checked in the order the user is most likely to hit, so the message
        they get names the actual thing that is missing.
        """
        if genai is None:
            return None, (
                "The 'google-genai' Python package is not installed on the server."
            )

        params = self.env['ir.config_parameter'].sudo()

        if params.get_param(PARAM_ENABLED, 'False') not in ('True', 'true', '1'):
            return None, (
                "AI suggestions are switched off. Enable them in "
                "Settings > Technical > System Parameters (%s)." % PARAM_ENABLED
            )

        api_key = (params.get_param(PARAM_API_KEY) or '').strip()
        if not api_key:
            return None, (
                "No API key is configured. Add one in Settings > Technical > "
                "System Parameters under %s." % PARAM_API_KEY
            )

        model = (params.get_param(PARAM_MODEL) or '').strip() or DEFAULT_MODEL
        return (api_key, model), None

    @api.model
    def ai_is_available(self):
        """True when the AI layer is configured and usable."""
        config, _reason = self._ai_get_config()
        return bool(config)

    # ------------------------------------------------------------------
    # Matching
    # ------------------------------------------------------------------
    @api.model
    def find_best_match_ai(self, text, ticket_type):
        """Semantic counterpart to find_best_match().

        Returns (record_or_empty, confidence, message).

        `message` is always human-readable and safe to show in the UI --
        on success it is the model's reasoning, on failure it explains what
        went wrong. This method never raises.
        """
        if not text or not text.strip():
            return self.browse(), 0.0, "There is no ticket text to match against."

        config, reason = self._ai_get_config()
        if not config:
            return self.browse(), 0.0, reason
        api_key, model = config

        # Only entries of the same type are candidates -- same rule the keyword
        # matcher uses, and it keeps the prompt small.
        candidates = self.search([('ticket_type', '=', ticket_type)])
        if not candidates:
            return self.browse(), 0.0, (
                "The knowledge base has no %s entries to match against yet." % ticket_type
            )

        payload = [
            {
                'id': record.id,
                'problem': record.problem_summary,
                'details': (record.problem_description or '')[:400],
            }
            for record in candidates
        ]

        try:
            client = genai.Client(
                api_key=api_key,
                http_options={'timeout': REQUEST_TIMEOUT_MS},
            )
            response = client.models.generate_content(
                model=model,
                contents=(
                    "Knowledge base:\n%s\n\nTicket (%s): %s"
                    % (json.dumps(payload, indent=2), ticket_type, text.strip())
                ),
                config={
                    'system_instruction': SYSTEM_PROMPT,
                    'response_mime_type': 'application/json',
                    'response_schema': RESPONSE_SCHEMA,
                    # Deterministic: the same ticket should get the same
                    # suggestion twice, which matters when demoing.
                    'temperature': 0,
                    # We pass no tools; turning this off silences the SDK's
                    # automatic-function-calling advisory.
                    'automatic_function_calling': {'disable': True},
                },
            )
        except Exception as error:
            # Deliberately broad. Network down, bad key, 429 free-tier rate
            # limit, 503 model overloaded, timeout, SDK drift -- the caller's
            # contract is that this never blows up a user action. The traceback
            # goes to the log.
            _logger.warning("maintenance_support: AI suggestion failed: %s", error, exc_info=True)
            return self.browse(), 0.0, (
                "Could not reach the AI service (%s). The ticket is unaffected -- "
                "assign it to a technician as usual." % type(error).__name__
            )

        # response_schema guarantees the shape, but a safety block or an empty
        # candidate list would leave no text at all -- so still check.
        try:
            data = json.loads(response.text)
        except (AttributeError, TypeError, ValueError) as error:
            _logger.warning("maintenance_support: unreadable AI response: %s", error)
            return self.browse(), 0.0, (
                "The AI service returned nothing usable. Assign the ticket as usual."
            )

        matched_id = data.get('matched_id')
        confidence = float(data.get('confidence') or 0.0)
        reasoning = (data.get('reasoning') or '').strip()

        if not matched_id:
            return self.browse(), confidence, (
                reasoning or "The AI found no genuine match in the knowledge base."
            )

        if confidence < AI_CONFIDENCE_THRESHOLD:
            return self.browse(), confidence, (
                "The AI's best guess was too uncertain (%.0f%%) to suggest: %s"
                % (confidence * 100, reasoning)
            )

        # Never trust an id straight from the model -- confirm it is one of the
        # records we actually offered.
        match = candidates.filtered(lambda r: r.id == matched_id)
        if not match:
            _logger.warning(
                "maintenance_support: AI returned id %s which was not a candidate", matched_id
            )
            return self.browse(), 0.0, (
                "The AI referenced an unknown knowledge base entry. Assign as usual."
            )

        return match, confidence, reasoning
