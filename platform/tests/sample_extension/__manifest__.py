{
    "name": "sample_extension",
    "version": "0.0.1.0.0",
    "summary": "Test add-on: a model with screens, and XML inheritance of the Environment screens",
    "author": "The SHISO Authors",
    "license": "AGPL-3.0-only",
    "depends": ["base"],
    "data": [
        "security/ir.model.access.csv",
        "security/sample_extension_notebook_security.xml",
        "views/sample_extension_notebook_views.xml",
        "views/tenancy_environment_views.xml",
    ],
    "contract": 1,
}
