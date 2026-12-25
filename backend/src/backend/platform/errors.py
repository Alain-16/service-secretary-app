"""Errors that every area can raise when a business rule says no.

They know nothing about the web. api.py decides which status code each one gets.
"""


class NotAllowedError(Exception):
    """This person's role does not permit what they tried to do."""


class ConflictError(Exception):
    """The request is understood, but it does not fit the current situation."""
