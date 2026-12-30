from django.contrib import admin
from .models import (
    ApprovalApplication,
    ApprovalHistory,
    HistoryDetail,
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
    UpdateHistory,
    UserExternalAccount,
)

admin.site.register(Ticket)
admin.site.register(TicketOutput)
admin.site.register(UpstreamRepository)
admin.site.register(ProcessTemplate)
admin.site.register(ProcessTemplatePhase)
admin.site.register(ApprovalApplication)
admin.site.register(ApprovalHistory)
admin.site.register(UpdateHistory)
admin.site.register(ProcessTemplatePhaseOutput)
admin.site.register(StageArtifact)
admin.site.register(MergeRequestTracking)
admin.site.register(HistoryDetail)
admin.site.register(UserExternalAccount)
admin.site.register(ProjectWorkspace)
admin.site.register(IdempotencyRecord)
admin.site.register(IntegrationOutbox)