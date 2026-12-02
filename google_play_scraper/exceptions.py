class GooglePlayScraperException(Exception):
    pass


class NotFoundError(GooglePlayScraperException):
    pass


class ExtraHTTPError(GooglePlayScraperException):
    pass


class DeveloperCatalogError(GooglePlayScraperException):
    """A developer catalog could not be parsed or fully traversed."""
