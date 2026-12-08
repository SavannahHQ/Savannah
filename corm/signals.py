from django.dispatch import Signal

# Sent with the keyword arguments community, event and payload.
hook_event = Signal()
