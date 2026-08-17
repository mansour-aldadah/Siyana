from odoo import api, fields, models


class MaintenanceDevice(models.Model):
    """A physical asset that tickets can be raised against.

    Merged in from Rua's `support.device`. Not in PROJECT_SPEC.md, but it
    turns "a printer is broken" into "THIS printer, serial X, in Finance,
    broke for the 4th time" -- which is what makes the dashboard useful.

    Renamed to maintenance.device to match the module's locked naming.
    No collision with Odoo's official maintenance.equipment.
    """
    _name = 'maintenance.device'
    _description = 'Maintenance Device'
    _order = 'name'

    name = fields.Char(
        string='Device Name',
        required=True,
    )

    device_type = fields.Selection(
        selection=[
            ('laptop', 'Laptop'),
            ('desktop', 'Desktop'),
            ('printer', 'Printer'),
            ('server', 'Server'),
            ('network', 'Network Device'),
            ('phone', 'Phone'),
            ('other', 'Other'),
        ],
        string='Device Type',
        required=True,
        default='laptop',
    )

    serial_number = fields.Char(string='Serial Number')
    operating_system = fields.Char(string='Operating System')

    user_id = fields.Many2one(
        comodel_name='res.users',
        string='Current User',
        help="Who normally uses this device.",
    )

    department = fields.Char(string='Department')

    # Odoo's standard archive flag: archived devices disappear from lists and
    # from the device dropdown, without breaking the tickets that reference them.
    active = fields.Boolean(default=True)

    ticket_ids = fields.One2many(
        comodel_name='maintenance.ticket',
        inverse_name='device_id',
        string='Tickets',
    )

    ticket_count = fields.Integer(
        string='Ticket Count',
        compute='_compute_ticket_count',
        store=True,
        help="How many tickets this device has generated. "
             "A high number means it is time to replace it.",
    )

    # Odoo 19 constraint API. The old `_sql_constraints = [...]` list is gone
    # from core; this is the replacement.
    # NULL is allowed more than once in SQL, so devices with no serial number
    # recorded yet do not clash with each other.
    _serial_number_uniq = models.Constraint(
        'unique (serial_number)',
        'That serial number is already registered on another device.',
    )

    @api.depends('ticket_ids')
    def _compute_ticket_count(self):
        for device in self:
            device.ticket_count = len(device.ticket_ids)
