"""Translatable worker messages. Processes without Qt can use them as plain text."""


def exception_message(error: BaseException) -> str:
    """Preserve messages carried by a processing exception through a queued signal."""
    if len(error.args) == 1 and isinstance(error.args[0], SourceMessage):
        return error.args[0]
    return str(error)


class SourceMessage(str):
    def __new__(cls, template: str, /, **fields):
        result = super().__new__(cls, template.format(**fields) if fields else template)
        result.template = template
        result.fields = fields
        return result

    def format_with(self, formatter):
        return formatter(self.template, **{
            key: value.format_with(formatter) if isinstance(value, SourceMessage) else value
            for key, value in self.fields.items()
        })

    @classmethod
    def join_parts(cls, template, parts):
        """Join independent messages while keeping their fields available to the UI."""
        items = iter(parts)
        result = next(items, "")
        for item in items:
            result = cls(template, left=result, right=item)
        return result

    def __getnewargs_ex__(self):
        return (self.template,), self.fields
