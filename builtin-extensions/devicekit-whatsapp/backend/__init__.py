"""devicekit-whatsapp — a daily sender for WhatsApp Business, built on the plan-18 app-driver model.

The app has no automation API, so this is the honest UI-automation case: version-keyed adapters
open a chat with the text filled in (an ``api.whatsapp.com/send`` link aimed at the package), check
the screen is the one they were taught, tap Send and confirm the composer emptied. A per-day ledger
keeps a post from going out twice, and an unconfirmed send is never retried automatically.
"""
