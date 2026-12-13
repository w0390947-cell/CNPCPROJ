"""Project archived display events without rewriting recorded evidence."""

from pydantic import JsonValue


def project_display_event(event: dict[str, JsonValue]) -> dict[str, JsonValue]:
    if event.get("kind") != "initial":
        return event
    # Earlier single-grid records include presentation-only source metadata.
    public = dict(event)
    record = public.get("input_record")
    if isinstance(record, dict):
        fields = {"input_basis", "dataset_id", "dataset_revision"}
        public["input_record"] = {
            name: value for name, value in record.items() if name not in fields
        }
    domain = public.get("domain")
    if isinstance(domain, dict):
        public["domain"] = {name: value for name, value in domain.items() if name != "bound_source"}
    return public
