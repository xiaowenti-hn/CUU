class DataBuilderError(ValueError):
    def __init__(self, message: str, *, status_code: int = 400, details=None):
        super().__init__(message)
        self.status_code = status_code
        self.details = details
