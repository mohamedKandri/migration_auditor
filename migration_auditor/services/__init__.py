"""Plain-Python building blocks of the auditor.

They do not depend on the ORM registry, which keeps them easy to unit test:
``connectors`` reads the old database, ``normalize`` turns raw values into
comparable ones, ``mapping`` resolves renamed fields and ``checks`` produces
findings.
"""
