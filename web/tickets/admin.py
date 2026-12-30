from django.contrib import admin
from .models import (
    ApplicationSnapshot,
    ApprovalApplication,
    ApprovalChain,
    AuditEvent,
    EntityFieldHistory,
    IdempotencyRecord,
    IntegrationOutbox,
    MergeRequestTracking,
    ProcessTemplate,
    ProcessTemplatePhase,
    ProcessTemplatePhaseOutput,
    ProjectWorkspace,
    StageArtifact,
    Ticket,
    TicketOutput,
    UpstreamRepository,
    UserExternalAccount,
)

admin.site.register(Ticket)
admin.site.register(TicketOutput)
admin.site.register(UpstreamRepository)
admin.site.register(ProcessTemplate)
admin.site.register(ProcessTemplatePhase)
admin.site.register(ApprovalChain)
admin.site.register(ApprovalApplication)
admin.site.register(ApplicationSnapshot)
admin.site.register(AuditEvent)
admin.site.register(ProcessTemplatePhaseOutput)
admin.site.register(StageArtifact)
admin.site.register(MergeRequestTracking)
admin.site.register(EntityFieldHistory)
admin.site.register(UserExternalAccount)
admin.site.register(ProjectWorkspace)
admin.site.register(IdempotencyRecord)
admin.site.register(IntegrationOutbox)