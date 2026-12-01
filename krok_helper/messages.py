"""Translatable worker messages. Processes without Qt can use them as plain text."""


def exception_message(error: BaseException | str) -> str:
    """Preserve messages carried by a processing exception through a queued signal."""
    if isinstance(error, str):
        return error
    if len(error.args) == 1 and isinstance(error.args[0], SourceMessage):
        return error.args[0]
    return str(error)


class SourceMessage(str):
    def __new__(cls, template: str, /, **fields):
        # Capture the cause before a worker or Qt signal turns it into plain text.
        fields = {name: exception_message(value) if isinstance(value, BaseException) else value
                  for name, value in fields.items()}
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
        """Join messages without making translation recurse once per diagnostic."""
        items = list(parts)

        def join(start, end):
            if end - start == 1:
                return items[start]
            middle = (start + end) // 2
            return cls(template, left=join(start, middle), right=join(middle, end))

        return join(0, len(items)) if items else ""

    def __getnewargs_ex__(self):
        return (self.template,), self.fields
