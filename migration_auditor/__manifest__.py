{
    "name": "Migration Auditor",
    "summary": "Compare a migrated database with the old one and report "
    "missing, changed or broken data",
    "version": "17.0.1.0.0",
    "category": "Technical/Migration",
    "author": "Migration Auditor Contributors",
    "website": "https://github.com/mohamedKandri/migration_auditor",
    "license": "LGPL-3",
    "depends": ["base", "web"],
    "external_dependencies": {"python": ["cryptography", "xlsxwriter"]},
    "data": [
        "security/security.xml",
        "security/ir.model.access.csv",
        "data/audit_preset_data.xml",
        "data/ir_cron_data.xml",
        "data/audit_profile_data.xml",
        "report/audit_report.xml",
        "wizard/mapping_import_views.xml",
        "views/audit_source_views.xml",
        "views/audit_profile_views.xml",
        "views/audit_mapping_views.xml",
        "views/audit_result_views.xml",
        "views/audit_run_views.xml",
        "views/menus.xml",
    ],
    # The OWL dashboard (static/src/dashboard/) and its asset bundle entry
    # come back once it is built.
    "images": ["static/description/banner.png"],
    "application": True,
    "installable": True,
}
