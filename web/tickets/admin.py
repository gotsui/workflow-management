from django.contrib import admin
from .models import (
    ProcessTemplate,
    ProcessTemplatePhase,
    Ticket,
    TicketOutput,
    UpstreamRepository,
)

admin.site.register(Ticket)
admin.site.register(TicketOutput)
admin.site.register(UpstreamRepository)
admin.site.register(ProcessTemplate)
admin.site.register(ProcessTemplatePhase)