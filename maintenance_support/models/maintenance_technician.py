from odoo import api, fields, models


class MaintenanceTechnician(models.Model):
    """A specialist who resolves tickets.

    Owned by: Nour (auto-assign logic).

    The auto-assign algorithm needs exactly two things from this model:
      1. `specialty` -> matched against ticket.ticket_type
      2. `active_tickets` -> used to load-balance (fewest wins)

    Contact details and the res.users link are merged in from Rua's
    `support.technician`.
    """
    _name = 'maintenance.technician'
    _description = 'Maintenance Technician'
    _order = 'name'

    name = fields.Char(
        string='Technician Name',
        required=True,
    )

    # Matched against maintenance.ticket.ticket_type during auto-assign.
    # 'both' comes from Rua's model and is genuinely useful: a generalist is
    # eligible for hardware AND software work, which shrinks the "nobody
    # available" edge case.
    specialty = fields.Selection(
        selection=[
            ('hardware', 'Hardware'),
            ('software', 'Software'),
            ('both', 'Hardware & Software'),
        ],
        string='Specialty',
        required=True,
        default='hardware',
    )

    user_id = fields.Many2one(
        comodel_name='res.users',
        string='Odoo User',
        help="Link to the login account, so the technician can see their own "
             "tickets in Odoo.",
    )

    phone = fields.Char(string='Phone')
    email = fields.Char(string='Email')

    # TWO DIFFERENT FLAGS -- do not merge them:
    #   available : on shift right now, eligible for auto-assign.
    #               Toggled daily. This is the one auto-assign filters on.
    #   active    : Odoo's archive flag. An ex-employee gets archived and
    #               disappears from the UI entirely, without deleting their
    #               ticket history.
    available = fields.Boolean(
        string='Available',
        default=True,
        help="Uncheck to take this technician out of the auto-assign pool "
             "(on leave, off shift, etc.).",
    )
    active = fields.Boolean(default=True)

    ticket_ids = fields.One2many(
        comodel_name='maintenance.ticket',
        inverse_name='technician_id',
        string='Assigned Tickets',
    )

    # The load-balancing number: how many tickets are currently on this
    # technician's plate. Stored so auto-assign can sort on it cheaply.
    active_tickets = fields.Integer(
        string='Active Tickets',
        compute='_compute_active_tickets',
        store=True,
        help="Tickets currently in progress or waiting for this technician. "
             "Auto-assign picks the technician with the lowest value.",
    )

    @api.depends('ticket_ids.state')
    def _compute_active_tickets(self):
        for technician in self:
            # 'waiting' counts as active: the technician still owns the
            # ticket, they are just blocked on a part or on the reporter.
            technician.active_tickets = len(
                technician.ticket_ids.filtered(
                    lambda t: t.state in ('in_progress', 'waiting')
                )
            )

    # ------------------------------------------------------------------
    # Auto-assign helper (called by maintenance.ticket.action_auto_assign)
    # ------------------------------------------------------------------
    @api.model
    def find_available(self, specialty):
        """Return the best technician for `specialty`, or an empty recordset.

        Rules:
          1. specialty matches the ticket type, OR the technician is a
             'both' generalist
          2. technician is available (and not archived -- Odoo filters
             active=False out of search() automatically)
          3. among those, pick the fewest active_tickets (load balancing)

        Returning an EMPTY recordset is a normal outcome, not an error --
        the caller handles it as the "no technician available" edge case.
        """
        candidates = self.search([
            ('specialty', 'in', [specialty, 'both']),
            ('available', '=', True),
        ])
        if not candidates:
            return self.browse()

        # min() over a recordset returns a single record. Ties are broken by
        # whichever comes first in the recordset (ordered by name).
        return min(candidates, key=lambda tech: tech.active_tickets)
