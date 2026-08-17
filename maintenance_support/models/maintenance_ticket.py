from odoo import api, fields, models
from odoo.exceptions import UserError


class MaintenanceTicket(models.Model):
    """The core object -- the whole ticket lifecycle lives here.

    THE CLOSED LOOP (this is the demo, it must work end to end):

        submit ticket
          -> action_find_suggestion()
               match found?  -> state 'suggested'
                                  -> action_accept_suggestion() -> 'resolved'
                                  -> action_reject_suggestion() -> auto-assign
               no match?     -> straight to auto-assign
          -> action_auto_assign()  -> technician + priority -> 'in_progress'
               (blocked on a part or the reporter? -> action_wait() -> 'waiting')
          -> action_resolve()      -> 'resolved' + response_time
          -> action_close()        -> 'closed' + pushed into maintenance.historical
                                      (which feeds the NEXT ticket's suggestion)

        action_reopen() sends a resolved/closed ticket back to 'new'.
    """
    _name = 'maintenance.ticket'
    _description = 'Maintenance Ticket'

    # Newest first. We deliberately do NOT sort by priority: its values are
    # words ('low'/'high'), so SQL would sort them alphabetically and put
    # 'high' above 'low' above 'medium' -- meaningless. Sorting is done in
    # the UI via filters/grouping instead.
    _order = 'create_date desc, id desc'

    # ------------------------------------------------------------------
    # Fields -- names locked by PROJECT_SPEC.md. Do not rename.
    # ------------------------------------------------------------------
    name = fields.Char(
        string='Title',
        required=True,
        help="Short problem summary. This text is matched against the "
             "historical knowledge base, so keep it descriptive.",
    )

    description = fields.Text(
        string='Description',
        help="Full problem description. Also fed into the suggestion matcher.",
    )

    # Drives BOTH the suggestion search and the technician assignment.
    ticket_type = fields.Selection(
        selection=[
            ('hardware', 'Hardware'),
            ('software', 'Software'),
        ],
        string='Type',
        required=True,
        default='hardware',
    )

    # Values locked by the spec. They render as stars via widget="priority"
    # in the views, which is why we can keep the readable names AND get the
    # nice widget Rua's version had.
    priority = fields.Selection(
        selection=[
            ('low', 'Low'),
            ('medium', 'Medium'),
            ('high', 'High'),
            ('urgent', 'Urgent'),
        ],
        string='Priority',
        default='medium',
        help="Set automatically during auto-assign (hardware -> High, "
             "software -> Medium) but can be overridden manually.",
    )

    # 'waiting' is merged in from Rua's model: the technician owns the ticket
    # but is blocked on a spare part or on the reporter answering.
    state = fields.Selection(
        selection=[
            ('new', 'New'),
            ('suggested', 'Suggested'),
            ('in_progress', 'In Progress'),
            ('waiting', 'Waiting'),
            ('resolved', 'Resolved'),
            ('closed', 'Closed'),
        ],
        string='Status',
        default='new',
        required=True,
        copy=False,
    )

    technician_id = fields.Many2one(
        comodel_name='maintenance.technician',
        string='Technician',
        copy=False,
        help="Set automatically by auto-assign.",
    )

    # The device this fault is about. OPTIONAL on purpose.
    #
    # Rua's version made it mandatory for hardware tickets via a
    # ValidationError. That reads well but it breaks the demo: step 1 of the
    # script is "show empty ticket form, submit a hardware fault", and a hard
    # constraint forces you to go create a device record first. Optional keeps
    # the flow fast and still lets you link a device whenever it matters.
    device_id = fields.Many2one(
        comodel_name='maintenance.device',
        string='Device',
        help="Optional. Link the faulty asset to track which devices fail most.",
    )

    # BOTH reporter fields, as agreed:
    #   requester_id  -> the real Odoo user (Rua's model, proper relation)
    #   reporter_name -> the spec's locked Char, auto-filled from the user
    # so nobody's code breaks and we still get a real link.
    requester_id = fields.Many2one(
        comodel_name='res.users',
        string='Requester',
        default=lambda self: self.env.user,
    )

    reporter_name = fields.Char(
        string='Reported By',
        compute='_compute_reporter_name',
        store=True,
        readonly=False,
        help="Filled from the requester, but can be overwritten when logging "
             "a ticket on behalf of someone without an Odoo account.",
    )

    suggestion_id = fields.Many2one(
        comodel_name='maintenance.historical',
        string='Suggested Solution',
        copy=False,
        readonly=True,
        help="The historical record matched against this ticket, if any.",
    )

    # Convenience mirror so the form can show the actual fix text without the
    # user having to open the related record. related= keeps it always in sync.
    suggestion_solution = fields.Text(
        string='Suggested Fix',
        related='suggestion_id.solution',
        readonly=True,
    )

    # Live preview while typing, before the ticket is ever saved.
    #
    # This is Rua's @api.onchange idea, done without touching the state
    # machine: it only previews what the matcher WOULD find. The real match
    # is committed by create() -> action_find_suggestion(). Non-stored, so it
    # costs nothing in the database.
    suggestion_preview = fields.Text(
        string='Likely Match',
        compute='_compute_suggestion_preview',
        help="What the matcher would suggest for the text entered so far.",
    )

    suggestion_accepted = fields.Boolean(
        string='Suggestion Accepted',
        copy=False,
        help="True if the user accepted the suggested fix, False if rejected.",
    )

    # Which of the two matching strategies produced suggestion_id. Worth
    # showing in the demo: some tickets are only ever found by the AI layer.
    suggestion_source = fields.Selection(
        selection=[
            ('keyword', 'Keyword Match'),
            ('ai', 'AI Match'),
        ],
        string='Found By',
        copy=False,
        readonly=True,
    )

    ai_reasoning = fields.Text(
        string='AI Reasoning',
        copy=False,
        readonly=True,
        help="Why the AI believes this historical entry matches. Read it before "
             "trusting the suggestion.",
    )

    ai_confidence = fields.Float(
        string='AI Confidence',
        copy=False,
        readonly=True,
        help="The AI's own confidence in the match, 0 to 1.",
    )

    resolution_note = fields.Text(
        string='Resolution Note',
        copy=False,
        help="How the problem was ACTUALLY solved. This text becomes the "
             "solution in the historical knowledge base when the ticket closes.",
    )

    cost = fields.Float(
        string='Maintenance Cost',
        default=0.0,
        help="Cost incurred fixing this ticket. Summed on the dashboard.",
    )

    # Lifecycle timestamps. resolved_date is the spec's locked name;
    # assigned_at and closed_at are merged in from Rua's model.
    assigned_at = fields.Datetime(string='Assigned On', copy=False, readonly=True)
    resolved_date = fields.Datetime(string='Resolved On', copy=False, readonly=True)
    closed_at = fields.Datetime(string='Closed On', copy=False, readonly=True)

    # Stored so the dashboard's pivot/graph views can aggregate (average) it.
    response_time = fields.Float(
        string='Response Time (hours)',
        compute='_compute_response_time',
        store=True,
        help="Hours between ticket creation and resolution.",
    )

    # Spec edge case #3: no technician available for this type. The ticket is
    # flagged and left in a queue instead of crashing or silently vanishing.
    is_queued = fields.Boolean(
        string='Waiting for Technician',
        copy=False,
        help="No technician was available for this ticket type. It is queued "
             "and will need assignment once someone frees up.",
    )

    # ------------------------------------------------------------------
    # Computes
    # ------------------------------------------------------------------
    @api.depends('requester_id')
    def _compute_reporter_name(self):
        """Mirror the requester's name into the spec's Char field.

        store=True + readonly=False means: auto-fill it, but let a human
        type over it (e.g. logging a ticket for a visitor with no account).
        """
        for ticket in self:
            if ticket.requester_id:
                ticket.reporter_name = ticket.requester_id.name

    @api.depends('create_date', 'resolved_date')
    def _compute_response_time(self):
        """Hours between creation and resolution. 0 until resolved."""
        for ticket in self:
            if ticket.create_date and ticket.resolved_date:
                delta = ticket.resolved_date - ticket.create_date
                # Clamped at 0: a negative average on the dashboard would be
                # nonsense, and there is no legitimate way to resolve a ticket
                # before it was created.
                ticket.response_time = max(0.0, delta.total_seconds() / 3600.0)
            else:
                ticket.response_time = 0.0

    @api.depends('name', 'description', 'ticket_type')
    def _compute_suggestion_preview(self):
        """Show the likely match live, as the user types the ticket."""
        Historical = self.env['maintenance.historical']

        for ticket in self:
            # Once the ticket is being worked on, the committed suggestion_id
            # is the truth -- a live preview would just be noise.
            if ticket.state not in ('new', 'suggested') or not ticket.name:
                ticket.suggestion_preview = False
                continue

            text = '%s %s' % (ticket.name or '', ticket.description or '')
            match, score = Historical.find_best_match(text, ticket.ticket_type)

            if match:
                ticket.suggestion_preview = (
                    "Likely match (%.0f%%): %s\n\n%s"
                    % (score * 100, match.problem_summary, match.solution or '')
                )
            else:
                ticket.suggestion_preview = (
                    "No close match in the knowledge base yet (best score "
                    "%.0f%%). This ticket will be assigned to a specialist."
                    % (score * 100)
                )

    # ------------------------------------------------------------------
    # Create override -- kicks off the loop automatically
    # ------------------------------------------------------------------
    @api.model_create_multi
    def create(self, vals_list):
        """Run the suggestion engine the moment a ticket is submitted.

        This is what makes the demo work: you save a new ticket and the
        suggestion is already there (or it is already assigned to a
        technician if nothing matched). No extra click needed.

        NOTE: suggestion and assignment are ALTERNATIVES, not both. Rua's
        version ran the matcher and assigned a technician in the same create,
        which meant an accepted suggestion still burned a technician's slot.
        """
        tickets = super().create(vals_list)

        # Only brand-new tickets enter the loop. Seeded/imported records that
        # arrive already resolved or closed are left exactly as they are.
        tickets.filtered(lambda t: t.state == 'new').action_find_suggestion()

        return tickets

    # ==================================================================
    # STEP 1 -- Smart suggestion (Rua)
    # ==================================================================
    def action_find_suggestion(self):
        """Search the knowledge base for a matching solved problem.

        Match found  -> suggestion_id set, state 'suggested'
        No match     -> fall straight through to auto-assign (spec step 5)
        """
        for ticket in self:
            # Guard: never re-run the loop on a ticket already being worked
            # on, resolved or closed.
            if ticket.state not in ('new', 'suggested'):
                continue

            # Title AND description both feed the matcher -- more keywords
            # means a better chance of a real match.
            search_text = '%s %s' % (ticket.name or '', ticket.description or '')

            match, _score = self.env['maintenance.historical'].find_best_match(
                search_text, ticket.ticket_type,
            )

            if match:
                ticket.write({
                    'suggestion_id': match.id,
                    'suggestion_source': 'keyword',
                    # A fresh keyword match supersedes any earlier AI verdict.
                    'ai_reasoning': False,
                    'ai_confidence': 0.0,
                })
                ticket.state = 'suggested'
            else:
                # Spec edge case #1: brand-new problem, nothing to suggest.
                ticket.suggestion_id = False
                ticket.action_auto_assign()

        return True

    def action_ai_suggestion(self):
        """Second-pass semantic match, run only when the user asks for it.

        This is the layer that catches tickets phrased in the reporter's own
        words rather than the knowledge base's. It is deliberately a button:
        no network call ever sits in the path of saving a ticket.

        Failure of any kind (no key, no network, timeout, unusable response)
        surfaces as a readable notification and changes nothing about the
        ticket -- the normal auto-assign path stays available.
        """
        self.ensure_one()

        # 'in_progress' is deliberately included. The tickets this layer exists
        # for are exactly the ones the keyword matcher misses -- and those get
        # auto-assigned the moment they are saved, landing in 'in_progress'.
        # Excluding it would hide the button in the one case it is for.
        if self.state not in ('new', 'suggested', 'in_progress'):
            raise UserError(
                "AI suggestions only apply to a ticket that has not been "
                "resolved or closed yet."
            )

        search_text = '%s %s' % (self.name or '', self.description or '')

        match, confidence, message = self.env['maintenance.historical'].find_best_match_ai(
            search_text, self.ticket_type,
        )

        if not match:
            # Not an error -- the AI genuinely found nothing, or the service
            # was unreachable. Either way the ticket is untouched.
            return self._notify(
                title="No AI match",
                message=message,
                warning=True,
            )

        values = {
            'suggestion_id': match.id,
            'suggestion_source': 'ai',
            'ai_reasoning': message,
            'ai_confidence': confidence,
        }

        # A ticket already being worked on keeps its technician and its state:
        # the suggestion is extra help for whoever holds it, not a reason to
        # unassign them and rewind the workflow.
        if self.state in ('new', 'suggested'):
            values['state'] = 'suggested'

        self.write(values)

        # reload=True is load-bearing: we just wrote suggestion_id,
        # ai_reasoning and ai_confidence, and the whole point is that the user
        # sees them without hunting for a refresh button.
        return self._notify(
            title="AI found a match (%.0f%% confident)" % (confidence * 100),
            message=message,
            reload=True,
        )

    def action_accept_suggestion(self):
        """User accepted the suggested fix -> ticket is resolved immediately.

        This is the fast path that makes response_time drop, which is goal #2
        in the spec (reduce response time).
        """
        for ticket in self:
            if not ticket.suggestion_id:
                raise UserError("There is no suggestion to accept on this ticket.")

            ticket.suggestion_accepted = True

            # The suggested fix becomes the actual resolution note.
            ticket.resolution_note = ticket.suggestion_id.solution

            # Feedback loop: this solution just worked again, so it ranks
            # higher for future tickets. THIS is the "smart" part.
            ticket.suggestion_id.success_count += 1

            ticket._mark_resolved()

        return True

    def action_reject_suggestion(self):
        """Spec edge case #4: user rejected the fix -> go to auto-assign."""
        for ticket in self:
            ticket.suggestion_accepted = False
            ticket.action_auto_assign()

        return True

    # ==================================================================
    # STEP 2 -- Auto-assign + priority (Nour)
    # ==================================================================
    def action_auto_assign(self):
        """Assign a specialist by ticket type, set priority, move to progress.

        Returns a UI notification when one or more tickets had to be queued
        because nobody was available (spec edge case #3).
        """
        queued = self.browse()

        for ticket in self:
            # --- Priority rule (we picked ONE rule and stick to it) ---------
            # hardware -> High, software -> Medium.
            # Anything already escalated to Urgent by a human is left alone.
            if ticket.priority != 'urgent':
                ticket.priority = 'high' if ticket.ticket_type == 'hardware' else 'medium'

            # --- Pick the least-loaded available specialist ----------------
            technician = self.env['maintenance.technician'].find_available(
                ticket.ticket_type,
            )

            if not technician:
                # EDGE CASE: nobody free. Flag it, leave the state where it
                # is, and do NOT crash.
                #
                # Rua's version raised a ValidationError here, which aborts
                # the whole transaction -- the ticket the user just typed
                # would vanish. The spec is explicit: "handle it, don't crash".
                ticket.is_queued = True
                ticket.technician_id = False
                queued |= ticket
                continue

            ticket.write({
                'technician_id': technician.id,
                'is_queued': False,
                'state': 'in_progress',
                'assigned_at': self.env.cr.now(),
            })

        if queued:
            # reload so the "waiting for technician" banner actually appears.
            return self._notify(
                title="No technician available",
                message=(
                    "%d ticket(s) were queued because no available technician "
                    "matches their type. They are flagged under the "
                    "'Waiting for Technician' filter." % len(queued)
                ),
                warning=True,
                reload=True,
            )

        return True

    # ==================================================================
    # STEP 3 -- Work, resolve, close (feeds the knowledge base)
    # ==================================================================
    def action_wait(self):
        """Block the ticket on a spare part or on the reporter (Rua's state)."""
        for ticket in self:
            if ticket.state != 'in_progress':
                raise UserError(
                    "Only a ticket that is in progress can be put on hold."
                )
            ticket.state = 'waiting'

        return True

    def action_resume(self):
        """Un-block a waiting ticket."""
        for ticket in self:
            if ticket.state != 'waiting':
                raise UserError("Only a waiting ticket can be resumed.")
            ticket.state = 'in_progress'

        return True

    def action_resolve(self):
        """Technician finished the job."""
        for ticket in self:
            if ticket.state not in ('in_progress', 'waiting'):
                raise UserError(
                    "Only a ticket that is in progress or waiting can be resolved."
                )
            if not ticket.resolution_note:
                raise UserError(
                    "Write a resolution note first -- it becomes the saved "
                    "solution in the knowledge base when this ticket closes."
                )
            ticket._mark_resolved()

        return True

    def action_close(self):
        """Close the ticket and push what we learned into the knowledge base.

        This is the step that closes the loop: the solution recorded here
        becomes a candidate suggestion for every future ticket.
        """
        for ticket in self:
            if ticket.state != 'resolved':
                raise UserError(
                    "Resolve the ticket before closing it, so the solution "
                    "can be saved to the knowledge base."
                )

            ticket._push_to_historical()
            ticket.write({
                'state': 'closed',
                'closed_at': self.env.cr.now(),
            })

        return True

    def action_reopen(self):
        """Send a resolved/closed ticket back to the start (Rua's action).

        The problem came back. Reset the lifecycle timestamps so response_time
        is measured from now, and drop it back to 'new'.

        We deliberately do NOT auto-re-run the matcher here: reopening usually
        means the suggested fix did not hold, so silently re-suggesting the
        same thing would be unhelpful. Press "Find Suggestion" to re-enter
        the loop by hand.
        """
        for ticket in self:
            if ticket.state not in ('resolved', 'closed'):
                raise UserError("Only a resolved or closed ticket can be reopened.")

            ticket.write({
                'state': 'new',
                'resolved_date': False,
                'closed_at': False,
                'suggestion_accepted': False,
            })

        return True

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _mark_resolved(self):
        """Shared by the accept-suggestion path and the technician path."""
        self.ensure_one()
        self.write({
            'state': 'resolved',
            # cr.now() -- NOT fields.Datetime.now() -- on purpose.
            #
            # create_date is written by the ORM as cr.now(), which is
            # "NOW() AT TIME ZONE 'UTC'" straight from PostgreSQL.
            # fields.Datetime.now() is plain datetime.now(), i.e. the app
            # server's LOCAL clock. This machine runs at UTC+3, so mixing the
            # two added a constant +3h to every response_time and quietly
            # inflated the dashboard. Using the same clock source as
            # create_date keeps the subtraction honest on any machine.
            'resolved_date': self.env.cr.now(),
            # No longer waiting on anybody.
            'is_queued': False,
        })
        # response_time recomputes itself (it depends on resolved_date).

    def _push_to_historical(self):
        """Create a knowledge-base entry from this ticket's resolution.

        Skipped when the ticket was solved BY an existing suggestion -- that
        record already exists and we already bumped its success_count, so
        writing another one would just duplicate the knowledge base.
        """
        self.ensure_one()

        if self.suggestion_accepted and self.suggestion_id:
            return self.suggestion_id

        # Nothing useful to record if the technician left no notes.
        if not self.resolution_note:
            raise UserError(
                "Add a resolution note before closing. It becomes the saved "
                "solution that future tickets are matched against."
            )

        return self.env['maintenance.historical'].create({
            'problem_summary': self.name,
            'problem_description': self.description,
            'ticket_type': self.ticket_type,
            'solution': self.resolution_note,
            # It has solved exactly one ticket so far: this one.
            'success_count': 1,
        })

    def _notify(self, title, message, warning=False, reload=False):
        """Return a non-blocking toast notification for the web client.

        Pass reload=True whenever the caller wrote fields the user needs to
        SEE. Returning any action from a button suppresses Odoo's automatic
        form reload, so without this the toast says "found a match" while the
        form still shows the old, empty values and the buttons that depend on
        them never appear.

        display_notification returns its `params.next` action, so chaining
        soft_reload there gives both the message and a refreshed form.
        """
        params = {
            'title': title,
            'message': message,
            'type': 'warning' if warning else 'success',
            'sticky': False,
        }
        if reload:
            params['next'] = {'type': 'ir.actions.client', 'tag': 'soft_reload'}

        return {
            'type': 'ir.actions.client',
            'tag': 'display_notification',
            'params': params,
        }
