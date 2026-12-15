from django.contrib import admin

from .models import AgencyBilling, ClientBilling, Invoice, StripeEvent

admin.site.register(AgencyBilling)
admin.site.register(ClientBilling)
admin.site.register(StripeEvent)


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = ("payer_name", "month", "total_cents", "status", "stripe_invoice_id")
    list_filter = ("status", "month")
