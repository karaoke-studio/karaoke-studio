"""Translatable worker messages. Processes without Qt can use them as plain text."""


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

    def __getnewargs_ex__(self):
        return (self.template,), self.fields
