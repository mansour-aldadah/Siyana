# Import order matters for readability only (Odoo resolves Many2one comodels
# lazily), but we declare the "lookup" models before the ticket that points
# at them.
from . import maintenance_device
from . import maintenance_technician
from . import maintenance_historical
from . import maintenance_ai  # extends maintenance.historical with the AI matcher
from . import maintenance_ticket
