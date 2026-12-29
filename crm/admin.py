from django.contrib import admin

from .models import (
    ApiToken, Attachment, Company, Contact, Deal, EmailActivity, EmailTemplate, ExchangeRate,
    FundingOpportunity, Note, SalesDocument, Stage, Task,
)


@admin.register(ExchangeRate)
class ExchangeRateAdmin(admin.ModelAdmin):
    list_display = ["currency", "eur_per_unit", "updated_at"]
    readonly_fields = ["updated_at"]


@admin.register(ApiToken)
class ApiTokenAdmin(admin.ModelAdmin):
    list_display = ["name", "user", "key_prefix", "created_at", "last_used_at"]
    list_select_related = ["user"]
    fields = ["name", "user", "key_prefix", "created_at", "last_used_at"]
    readonly_fields = ["user", "key_prefix", "created_at", "last_used_at"]

    def has_add_permission(self, request):
        # Keys are shown only once, so they are issued with the create_api_token command.
        return False


@admin.register(FundingOpportunity)
class FundingOpportunityAdmin(admin.ModelAdmin):
    readonly_fields = ["completed"]


admin.site.register([Company, Contact, Deal, Task, Note, EmailTemplate, EmailActivity, SalesDocument, Attachment, Stage])
