import re

from odoo import api, fields, models

# ----------------------------------------------------------------------
# Smart-suggestion tuning knobs (Rua owns this file)
# ----------------------------------------------------------------------

# A match must score at least this to be shown as a suggestion.
# Anything below is treated as "no match" -> the ticket goes to auto-assign.
# This is spec edge case #2 (weak/partial similarity shows no suggestion).
SIMILARITY_THRESHOLD = 0.4

# Words carrying no diagnostic meaning. Dropping them stops sentences like
# "the printer is not working" from matching everything just because they
# share "the" and "is".
STOPWORDS = {
    'the', 'and', 'for', 'with', 'not', 'was', 'are', 'but', 'you', 'this',
    'that', 'has', 'have', 'had', 'get', 'got', 'can', 'cannot', 'cant',
    'its', 'when', 'from', 'been', 'being', 'they', 'them', 'his', 'her',
    'our', 'out', 'off', 'all', 'any', 'again', 'after', 'before', 'now',
    'then', 'there', 'here', 'while', 'does', 'doesnt', 'didnt', 'wont',
    'issue', 'problem', 'please', 'help', 'need', 'needs',
}


def tokenize(text):
    """Turn free text into a set of comparable keywords.

    lowercase -> strip punctuation -> split -> drop short words + stopwords.

    Returns a SET, so duplicated words do not inflate the score.
    """
    if not text:
        return set()

    # Lowercase, then replace every non-alphanumeric run with a single space.
    cleaned = re.sub(r'[^a-z0-9]+', ' ', text.lower())

    return {
        word for word in cleaned.split()
        if len(word) > 2 and word not in STOPWORDS
    }


class MaintenanceHistorical(models.Model):
    """Knowledge base of problems that have already been solved.

    Every closed ticket feeds a record in here, and every new ticket is
    matched against it. That is the loop that makes the suggestions get
    better the more the system is used.
    """
    _name = 'maintenance.historical'
    _description = 'Historical Solved Problem'

    # Highest success_count first. This IS the ranking rule from the spec --
    # keeping it as _order means every search() is pre-ranked for free.
    _order = 'success_count desc, id desc'

    # Used as the display name in Many2one dropdowns (e.g. ticket.suggestion_id).
    _rec_name = 'problem_summary'

    problem_summary = fields.Char(
        string='Problem Summary',
        required=True,
        help="Short description of the problem. This is the text that new "
             "tickets are matched against -- keep it keyword-rich.",
    )

    # Merged in from Rua's support.solution. Full context for the technician
    # reading the entry.
    #
    # DELIBERATELY NOT SCORED. The spec says "compare new ticket text against
    # problem_summary", and there is a good reason to keep it that way: the
    # more text you throw into the matcher, the more accidental word overlap
    # you get, and every ticket starts matching something. Scoring stays tight
    # on the summary; this field is here for humans to read.
    problem_description = fields.Text(
        string='Problem Details',
        help="Full context of the original problem. Shown to technicians; "
             "not used by the matching engine.",
    )

    # Odoo archive flag: retire an outdated solution without deleting the
    # history. Archived entries are skipped by search(), so they stop being
    # suggested automatically.
    active = fields.Boolean(default=True)

    ticket_type = fields.Selection(
        selection=[
            ('hardware', 'Hardware'),
            ('software', 'Software'),
        ],
        string='Type',
        required=True,
        default='hardware',
    )

    solution = fields.Text(
        string='Solution',
        required=True,
        help="The fix that actually worked. Copied into the ticket's "
             "resolution note when a user accepts this suggestion.",
    )

    # Incremented every time a user ACCEPTS this record as the fix for a
    # ticket. Drives the ranking -- this is the "smart" part of the feature.
    success_count = fields.Integer(
        string='Success Count',
        default=0,
        help="How many times this solution resolved a ticket. "
             "Suggestions are ranked by this, highest first.",
    )

    # ------------------------------------------------------------------
    # Matching engine
    # ------------------------------------------------------------------
    def _similarity(self, ticket_tokens):
        """Score this historical record against an already-tokenized ticket.

        Formula: (shared keywords) / (keywords in THIS record's summary)

        Read it as: "how much of this known problem shows up in the ticket?"

        Chosen over plain Jaccard because a ticket description is usually far
        longer than a problem summary -- Jaccard would divide by the union and
        drive every real match below the threshold.

        Worked examples (threshold 0.4):
          summary "printer paper jam" vs "office printer has a paper jam"
              shared {printer, paper, jam} = 3 of 3 -> 1.00  MATCH
          summary "printer paper jam" vs "printer will not turn on"
              shared {printer}          = 1 of 3 -> 0.33  NO MATCH
          summary "printer paper jam" vs "laptop battery not charging"
              shared {}                 = 0 of 3 -> 0.00  NO MATCH
        """
        self.ensure_one()

        known_tokens = tokenize(self.problem_summary)
        if not known_tokens:
            return 0.0

        shared = known_tokens & ticket_tokens
        return len(shared) / len(known_tokens)

    @api.model
    def find_best_match(self, text, ticket_type):
        """Find the best historical match for a ticket.

        Returns a tuple: (record_or_empty_recordset, score)

        Steps, straight from the spec:
          1. only consider records of the SAME ticket_type
          2. score each one by keyword overlap
          3. ties break toward the higher success_count
          4. below SIMILARITY_THRESHOLD -> return empty (no suggestion)
        """
        ticket_tokens = tokenize(text)
        if not ticket_tokens:
            return self.browse(), 0.0

        # Already ordered by success_count DESC thanks to _order. Because the
        # comparison below is a strict ">", the first record to reach a given
        # score wins -- which is exactly "rank by success_count DESC".
        candidates = self.search([('ticket_type', '=', ticket_type)])

        best_record = self.browse()
        best_score = 0.0

        for candidate in candidates:
            score = candidate._similarity(ticket_tokens)
            if score > best_score:
                best_record = candidate
                best_score = score

        # Below the threshold counts as no match at all. We still return the
        # score so the caller can log/show why nothing was suggested.
        if best_score < SIMILARITY_THRESHOLD:
            return self.browse(), best_score

        return best_record, best_score
