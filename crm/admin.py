from django.contrib import admin

from .models import PhoneSettings, TrackingNumber

admin.site.register(PhoneSettings)
admin.site.register(TrackingNumber)
