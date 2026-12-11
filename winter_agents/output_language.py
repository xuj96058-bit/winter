"""Select authored wording for one job, independently of the browser session."""


def wording(output_language):
    def select(traditional_chinese, english):
        return english if output_language == "en" else traditional_chinese
    return select


def source_quote(text):
    return "\n".join("> " + line for line in text.splitlines())
