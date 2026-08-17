{
    # Technical name is 'maintenance_support' (NOT 'maintenance') because Odoo
    # already ships an official 'maintenance' addon. The MODEL names below are
    # exactly as agreed in PROJECT_SPEC.md: maintenance.ticket / .technician /
    # .historical — none of those collide with the official addon's models
    # (maintenance.equipment / .request / .team).
    'name': 'Unified Maintenance & Technical Support',
    'summary': 'Unified hardware + software ticketing with smart suggestions and auto-assignment',
    'description': """
Unified Maintenance & Technical Support System
==============================================
One platform for hardware and software tickets.

The closed loop:
    submit ticket -> smart suggestion from historical
      -> accepted  : resolved
      -> rejected / no match : auto-assign to a specialist + priority
      -> technician resolves -> ticket enters historical -> feeds future suggestions
    """,
    'author': 'Hackathon Team (Rua, Nour, Mansour)',
    'category': 'Services/Maintenance',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',

    # 'base' only. Nothing in the spec requires mail/chatter, and scope
    # discipline says do not pull in features outside PROJECT_SPEC.md.
    'depends': ['base'],

    # Load order matters: security must come after the models are known, and
    # menus must come last because the actions they point at are defined in
    # the view files above them.
    'data': [
        # Groups first: the access CSV and the menus both reference them.
        'security/security.xml',
        'security/ir.model.access.csv',
        'data/maintenance_config.xml',
        'views/maintenance_device_views.xml',
        'views/maintenance_technician_views.xml',
        'views/maintenance_historical_views.xml',
        'views/maintenance_ticket_views.xml',
        'views/maintenance_dashboard_views.xml',
        'views/maintenance_menus.xml',
    ],

    # Seed data lives in demo/ so it loads only when the database is created
    # with demo data enabled. See the run instructions: we create the DB with
    # demo data ON so the suggestion engine has a knowledge base to match against.
    'demo': [
        'demo/maintenance_demo.xml',
    ],

    'application': True,
    'installable': True,
}
