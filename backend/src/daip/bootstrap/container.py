from redis.asyncio import Redis

from daip.application.access import ResourceAccessService
from daip.application.admin.notices import PublishedNotices
from daip.application.agents.attachments import AssistantAttachments
from daip.application.agents.conversations import AssistantConversationService
from daip.application.agents.execution import AssistantAgentService
from daip.application.agents.management import AgentManagementService
from daip.application.agents.preparations import AgentPreparations
from daip.application.agents.runs import AgentRunService
from daip.application.agents.skill_scripts import AssistantSkillScripts
from daip.application.billing.trace import InvocationTraceService
from daip.application.chat.agent import ChatAgentService
from daip.application.chat.context import ChatContextConfig, ChatContextService
from daip.application.chat.runs import ChatRunService
from daip.application.developer.governance import ApplicationGovernanceService
from daip.application.developer.management import DeveloperManagementService
from daip.application.developer.resources import DeveloperResourceQueries
from daip.application.execution.admission import RunAdmission
from daip.application.execution.authorization import ModelExecutionAuthorization
from daip.application.execution.content_access import RunContentAccess
from daip.application.execution.executor import InferenceExecutor
from daip.application.execution.lifecycle import RunLifecycle
from daip.application.execution.public_runs import PublicRunService
from daip.application.execution.recovery import RunRecovery
from daip.application.execution.references import RunReferences
from daip.application.files.commands import FileCommands
from daip.application.files.enrollments import FileEnrollmentRelease
from daip.application.files.inputs import FileInputService
from daip.application.files.objects import FileObjects
from daip.application.files.parsing import DocumentParsing
from daip.application.files.queries import FileQueries
from daip.application.identity.accounts import AccountService
from daip.application.knowledge.commands import KnowledgeCommands
from daip.application.knowledge.dependencies import KnowledgeDependencies
from daip.application.knowledge.documents import KnowledgeDocuments
from daip.application.knowledge.graph.jobs import GraphJobs
from daip.application.knowledge.graph.runs import GraphRuns
from daip.application.knowledge.jobs import KnowledgeJobs
from daip.application.knowledge.origin import KnowledgeOriginGuard
from daip.application.knowledge.preparation import KnowledgePreparation, PreparationCallbacks
from daip.application.knowledge.queries import KnowledgeQueries
from daip.application.knowledge.settings import KnowledgeConfiguration
from daip.application.models.configuration import ModelConfigurationService
from daip.application.models.management import ModelManagementService
from daip.application.models.trials import ModelTrialService
from daip.application.operations.cancellation import OperationCancellation
from daip.application.operations.queries import OperationQueries
from daip.application.skills.commands import SkillCommands
from daip.application.skills.management import PreparationSkillOwners, SkillManagementService
from daip.application.skills.queries import SkillQueries
from daip.application.work.agent import WorkAgentService
from daip.application.work.context import WorkAgentContext, WorkspacePolicy
from daip.application.work.runs import WorkRunService
from daip.application.work.schedules import WorkSchedules
from daip.application.work.tasks import WorkTasks
from daip.bootstrap.adapters import (
    create_assistant_agent_factory,
    create_assistant_checkpoint_cleanup,
    create_attachment_parser,
    create_chat_agent_factory,
    create_chat_checkpoint_cleanup,
    create_document_parsing_support,
    create_graph,
    create_models,
    create_parser,
    create_vector_store,
    create_web_search,
    create_workspace_checkpoint_cleanup,
    create_workspace_kernel,
    create_workspace_reader,
)
from daip.bootstrap.file_storage import create_file_storage
from daip.bootstrap.sandbox import create_sandbox_factory
from daip.bootstrap.settings import Settings
from daip.infrastructure.credentials import CredentialCipher
from daip.infrastructure.database import Database
from daip.infrastructure.login_limits import LoginRateLimiter
from daip.modules.agents.public import AgentService, AssistantConversations
from daip.modules.billing.public import (
    BillingTraceQueries,
    CreditService,
    MeteringService,
    UsageFactsService,
    UsageService,
)
from daip.modules.chat.public import ChatService, MessageActionService
from daip.modules.developer.public import (
    APIRequestService,
    ApplicationService,
    KeyMeteringPolicy,
    KeyService,
    ResourceGrantService,
    ResourceLimitService,
)
from daip.modules.files.public import ATTACHMENT_PARSER_VERSION, FileJobs, FileService, ParsingSettingsService
from daip.modules.identity.public import (
    DirectorySync,
    IdentityAdminService,
    IdentityService,
    Siam,
    SsoAdministration,
    SsoConfig,
)
from daip.modules.knowledge.public import (
    GraphService,
    GraphStore,
    KnowledgeDefaultsService,
    KnowledgeService,
    KnowledgeSharing,
)
from daip.modules.mcp.public import McpService
from daip.modules.models.public import SummaryPolicy
from daip.modules.operations.public import OperationsService
from daip.modules.skills.public import SkillService
from daip.modules.work.public import WorkAgentStore, WorkService
from daip.runtime.outbox import OutboxStore
from daip.runtime.runs import RunStore


class Container:
    def __init__(self, settings: Settings, *, api_process: bool = False) -> None:  # noqa: PLR0915 - explicit process composition

        self.settings = settings
        self.database = Database(
            settings.database_url.get_secret_value(),
            pool_size=settings.api_db_pool_size if api_process else 5,
            max_overflow=settings.api_db_max_overflow if api_process else 5,
        )
        self.redis = Redis.from_url(settings.redis_url.get_secret_value(), decode_responses=True)
        self.login_limits = LoginRateLimiter(self.redis, settings.worker_queue)
        self.cipher = CredentialCipher(settings.credential_key.get_secret_value())
        self.identity = IdentityService(
            settings.session_ttl_seconds, enforce_sso=True, force_local=settings.sso_force_local
        )
        self.skills = SkillService()
        sso_config = SsoConfig(
            origin=settings.sso_origin,
            secure_cookie=settings.cookie_secure,
            siam=settings.sso_siam,
            client_id=settings.sso_client_id,
            secret=settings.sso_client_secret,
            idm=settings.sso_idm,
            force_local=settings.sso_force_local,
        )
        self.sso = SsoAdministration(sso_config)
        self.directory_sync = DirectorySync(self.database, sso_config)
        self.siam = Siam(sso_config, self.redis, settings.worker_queue)
        self.mcp = McpService(
            self.database,
            self.identity,
            self.cipher,
            settings.mcp_allowed_endpoints,
            redis=self.redis,
            namespace=settings.worker_queue,
        )
        self.admin_identity = IdentityAdminService(self.identity)
        self.operations = OperationsService()
        self.files = FileService(create_file_storage(settings), self.identity)
        self.file_objects = FileObjects(self.database, self.files)
        self.file_jobs = FileJobs(self.files, self.database.sessions)
        self.file_inputs = FileInputService(self.database, self.files, create_parser(), self.file_objects)
        self.attachment_inputs = FileInputService(
            self.database,
            self.files,
            create_attachment_parser(),
            self.file_objects,
            parser_version=ATTACHMENT_PARSER_VERSION,
        )
        self.parsing_settings = ParsingSettingsService(self.cipher)
        parsing_client, parsing_validator, parsing_decoder = create_document_parsing_support()
        self.document_parsing = DocumentParsing(
            self.database,
            self.files,
            self.file_inputs,
            self.identity,
            self.parsing_settings,
            parsing_client,
            parsing_validator,
            parsing_decoder,
        )
        self.models = create_models(
            self.cipher,
            settings.model_transport_seconds,
            connect_timeout_seconds=settings.provider_connect_timeout_seconds,
        )
        self.model_configuration = ModelConfigurationService(self.database, self.models, self.identity)
        self.agents, self.work = AgentService(), WorkService()
        self.published_notices = PublishedNotices(self.operations, self.agents, self.skills)
        self.work_agent_store = WorkAgentStore(self.work)
        self.knowledge = KnowledgeService(
            self.files,
            self.identity,
            self.models,
            preparation_skill_owner=PreparationSkillOwners(self.agents, self.work).resolve,
        )
        self.files.library_access = self.knowledge.materials.authorize_library_file
        self.files.library_locks = self.knowledge.materials.lock_library_sources
        self.knowledge_sharing = KnowledgeSharing(
            self.knowledge, self.identity, settings.credential_key.get_secret_value().encode()
        )
        self.knowledge_defaults = KnowledgeDefaultsService(self.models)
        self.knowledge_configuration = KnowledgeConfiguration(self.database, self.knowledge, self.models)
        self.credits = CreditService()
        self.usage_facts = UsageFactsService()
        self.key_metering = KeyMeteringPolicy(self.usage_facts, self.identity)
        self.metering = MeteringService(self.key_metering, self.identity.department_of)
        self.usage = UsageService(self.credits, self.metering)
        self.applications = ApplicationService(self.identity)
        self.keys = KeyService(
            self.applications,
            self.models,
            self.identity,
            self.usage_facts,
            self.agents.application_candidates,
            self.mcp.publications.candidate_ids,
        )
        self._configure_resource_access()
        self.developer_management = DeveloperManagementService(self.applications, self.keys, self.models)
        self.application_governance = ApplicationGovernanceService(
            self.applications,
            self.resource_access,
            self.metering,
            self.models,
            self.agents,
            self.mcp,
            self.resource_limits,
        )
        self.runs = RunStore()
        self.run_admission = RunAdmission(
            self.models, self.usage, self.runs, total_timeout_seconds=settings.provider_total_timeout_seconds
        )
        self.run_references = RunReferences(self.runs)
        self.work_runs = WorkRunService(
            self.work, self.agents, self.models, self.identity, self.usage, self.runs, admission=self.run_admission
        )
        self.model_management = ModelManagementService(
            self.models, self.run_references, self.keys, self.agents, knowledge=self.knowledge
        )
        self.accounts = AccountService(self.identity, self.skills, self.admin_identity)
        self.agent_management = AgentManagementService(
            self.agents,
            self.applications,
            self.models,
            self.work,
            self.run_references,
            self.knowledge,
            files=self.files,
        )
        self.agent_runs = AgentRunService(
            self.agents, self.agent_management, self.keys, self.runs, self.identity, admission=self.run_admission
        )
        self.chat = ChatService()
        self.run_lifecycle = RunLifecycle(self.chat, self.work, self.work_agent_store)
        self.run_recovery = RunRecovery(self.database.sessions, self.runs, self.usage, self.run_lifecycle)
        self.skill_management = SkillManagementService(
            self.skills, self.agents, self.work, self.knowledge, chat=self.chat
        )
        self.chat_context = ChatContextService(
            self.database,
            self.chat,
            self.models,
            self.identity,
            self.files,
            self.run_admission,
            runs=self.runs,
            usage=self.usage,
            config=ChatContextConfig(
                settings.chat_context_input_tokens,
                settings.chat_summary_output_tokens,
                settings.chat_summary_trigger_tokens,
                settings.chat_summary_keep_tokens,
            ),
        )
        self.invocation_traces = InvocationTraceService(
            self.database, BillingTraceQueries(), self.runs, self.chat_context.memory, self.agents
        )
        self.chat_agent = ChatAgentService(
            self.chat_context,
            create_chat_agent_factory(settings),
            create_chat_checkpoint_cleanup(settings),
            trigger_tokens=settings.chat_summary_trigger_tokens,
            keep_tokens=settings.chat_summary_keep_tokens,
            timeout_seconds=settings.provider_total_timeout_seconds + 10,
            summary_input_tokens=settings.chat_summary_input_tokens,
        )
        self.model_trials = ModelTrialService(self.models, self.runs, self.run_admission)
        self.message_actions, self.admission = (
            MessageActionService(self.chat, self.identity),
            ChatRunService(
                self.chat,
                self.models,
                self.usage,
                self.runs,
                self.files,
                admission=self.run_admission,
                database=self.database,
                file_inputs=self.attachment_inputs,
                agent=self.chat_agent,
            ),
        )
        self.vectors = create_vector_store(settings)
        self.knowledge_jobs = KnowledgeJobs(
            self.database,
            self.knowledge,
            self.file_inputs,
            self.files,
            self.models,
            self.runs,
            self.usage,
            self.vectors,
            admission=self.run_admission,
        )
        self.knowledge_origin = KnowledgeOriginGuard(self.resource_access)
        self.knowledge_preparation = KnowledgePreparation(
            self.database,
            self.knowledge,
            self.models,
            self.runs,
            self.usage,
            self.keys,
            self.applications,
            self.vectors,
            settings.knowledge_rerank_batch_tokens,
            admission=self.run_admission,
            resource_guard=self.knowledge_origin.retrieval,
            query_timeout_seconds=settings.knowledge_query_timeout_seconds,
            rerank_timeout_seconds=settings.knowledge_rerank_timeout_seconds,
            embedding_timeout_seconds=settings.knowledge_embedding_timeout_seconds,
        )
        self._configure_resource_facades()
        self.assistant_attachments = AssistantAttachments(self.attachment_inputs, self.files)
        self.assistant_agent = AssistantAgentService(
            self.database,
            self.agents,
            AssistantConversations(),
            self.models,
            self.identity,
            self.runs,
            self.run_admission,
            self.usage,
            self.knowledge_preparation,
            create_assistant_agent_factory(settings),
            create_assistant_checkpoint_cleanup(settings),
            SummaryPolicy(
                settings.chat_summary_trigger_tokens,
                settings.chat_summary_keep_tokens,
                settings.chat_summary_input_tokens,
                settings.chat_summary_output_tokens,
            ),
            input_tokens=settings.chat_context_input_tokens,
            timeout_seconds=settings.provider_total_timeout_seconds + 10,
            attachments=self.assistant_attachments,
            usage_facts=self.usage_facts,
        )
        self.agent_runs.execution = self.assistant_agent
        self.assistant_conversations = AssistantConversationService(
            self.database,
            AssistantConversations(),
            self.models,
            self.runs,
            self.run_admission,
            self.knowledge_preparation,
            self.identity,
            self.assistant_agent,
            self.agents,
            self.file_commands,
        )
        self.agent_preparations = AgentPreparations(self.database, self.keys, self.agents, self.knowledge_preparation)
        self.agent_runs.knowledge = self.knowledge_preparation
        self.agent_management.knowledge = self.knowledge_preparation
        self.work_runs.knowledge = self.knowledge_preparation
        agent_runs_callbacks = PreparationCallbacks(
            finalize=self.agent_runs.finalize_knowledge,
            check_dependencies=self.agent_runs.check_knowledge_dependencies,
        )
        self.knowledge_preparation.configure_workflows(
            agent_chat=PreparationCallbacks(
                finalize=self.assistant_conversations.finalize,
                check_dependencies=self.assistant_conversations.check_preparation,
            ),
            agent_preview=agent_runs_callbacks,
            agent_invocation=agent_runs_callbacks,
            work_turn=PreparationCallbacks(
                finalize=self.work_runs.finalize_knowledge,
                check_dependencies=self.work_runs.check_knowledge_dependencies,
                on_terminal=self.work_runs.release_knowledge,
            ),
        )
        self.graph = GraphService(self.knowledge)
        self.graph_store = GraphStore(self.graph)
        self.graph_runs = GraphRuns(
            self.database,
            self.graph_store,
            self.models,
            self.runs,
            self.usage,
            admission=self.run_admission,
        )
        self.run_content = RunContentAccess(self.agents, self.work, self.graph_runs, self.knowledge_preparation)
        self.graph_sdk = create_graph(settings)
        self.graph_jobs = GraphJobs(self.database, self.graph_store, self.graph_runs, self.graph_sdk)
        self.outbox = OutboxStore()
        self.public_runs = PublicRunService(self.keys, self.models, self.usage, self.runs, admission=self.run_admission)
        self.sandbox = create_sandbox_factory(settings)
        self.assistant_agent.scripts = AssistantSkillScripts(
            self.database,
            self.runs,
            self.work_agent_store,
            self.sandbox,
            self.skills,
            self.files,
            self.file_objects,
            limit=settings.assistant_sandbox_max_concurrent,
            image=settings.sandbox_image,
            lifetime=settings.sandbox_run_seconds,
        )
        self.work_agent = WorkAgentService(
            WorkAgentContext(
                database=self.database,
                identity=self.identity,
                models=self.models,
                skills=self.skills,
                usage=self.usage,
                runs=self.runs,
                admission=self.run_admission,
                files=self.files,
                objects=self.file_objects,
                queries=self.file_queries,
                inputs=self.file_inputs,
                tasks=self.work_agent_store,
                kernel=create_workspace_kernel(settings),
                sandbox=self.sandbox,
                reader=create_workspace_reader(),
                web_search=create_web_search(settings),
                checkpoint_cleanup=create_workspace_checkpoint_cleanup(settings),
                policy=WorkspacePolicy(
                    run_seconds=settings.sandbox_run_seconds,
                    sandbox_image=settings.sandbox_image,
                    sandbox_max_concurrent=settings.sandbox_max_concurrent,
                    input_tokens=settings.chat_context_input_tokens,
                    summary=SummaryPolicy(
                        settings.chat_summary_trigger_tokens,
                        settings.chat_summary_keep_tokens,
                        settings.chat_summary_input_tokens,
                        settings.chat_summary_output_tokens,
                    ),
                ),
            )
        )
        self.work_schedules = WorkSchedules(self.work_agent)
        self.work_tasks = WorkTasks(self.work, self.work_agent, self.work_runs)
        self.execution_authorization = ModelExecutionAuthorization(
            database=self.database,
            chat_context=self.chat_context,
            keys=self.keys,
            graph_runs=self.graph_runs,
            run_content=self.run_content,
            knowledge_preparation=self.knowledge_preparation,
            knowledge_origin=self.knowledge_origin,
            knowledge_jobs=self.knowledge_jobs,
            identity=self.identity,
            models=self.models,
            resource_access=self.resource_access,
            files=self.files,
            assistant_conversations=self.assistant_conversations,
            assistant_agent=self.assistant_agent,
            work_agent=self.work_agent,
        )
        self.run_executor = InferenceExecutor(
            sessions=self.database.sessions,
            runs=self.runs,
            usage=self.usage,
            chat=self.chat,
            provider_factory=self.execution_authorization.prepare_provider,
            lease_seconds=settings.lease_seconds,
            timeout_seconds=settings.provider_timeout_seconds,
            first_response_timeout_seconds=settings.model_first_response_seconds,
            idle_timeout_seconds=settings.model_idle_seconds,
            total_timeout_seconds=settings.provider_total_timeout_seconds,
            lifecycle=self.run_lifecycle,
            before_provider=self.execution_authorization.require,
            chat_agent=self.chat_agent,
            assistant_agent=self.assistant_agent,
        )

        self.assistant_agent.model_executor = self.run_executor.execute

    def _configure_resource_facades(self) -> None:
        self.skill_commands = SkillCommands(
            self.database, self.skills, self.skill_management, self.resource_access, self.file_queries
        )
        self.skill_queries = SkillQueries(self.database, self.skills, self.resource_access)
        self.knowledge_jobs.origin_guard = self.knowledge_origin
        self.knowledge_jobs.document_parsing = self.document_parsing
        self.document_parsing.authorize_origin = self.knowledge_jobs.authorize_parse_origin
        self.operation_queries = OperationQueries(
            self.database, self.resource_access, self.knowledge, self.knowledge_preparation
        )
        self.operation_cancellation = OperationCancellation(self.operation_queries)
        self.knowledge_commands = KnowledgeCommands(
            self.database,
            self.knowledge,
            self.models,
            self.usage,
            self.resource_access,
            self.knowledge_preparation,
            self.operation_queries,
        )
        self.knowledge_queries = KnowledgeQueries(self.database, self.knowledge, self.resource_access)
        self.knowledge_documents = KnowledgeDocuments(
            self.database, self.knowledge, self.files, self.file_inputs, self.file_objects
        )
        self.knowledge_queries.document_workflows = self.knowledge_documents
        self.knowledge_commands.documents = self.knowledge_documents
        self.knowledge_dependencies = KnowledgeDependencies(self.agents, self.work, self.resource_grants)
        self.knowledge.references.base_references = self.knowledge_dependencies.inspect

    def _configure_resource_access(self) -> None:
        self.resource_grants = ResourceGrantService(self.applications)
        self.api_requests = APIRequestService(self.keys)
        self.resource_limits = ResourceLimitService(
            self.keys, self.redis, self.settings.worker_queue, platform_rpm=self.settings.resource_rpm_limit
        )
        self.resource_access = ResourceAccessService(
            self.identity, self.keys, self.resource_grants, self.api_requests, self.files, self.knowledge, self.skills
        )

        self.developer_resources = DeveloperResourceQueries(self.applications, self.resource_access)
        self.file_commands = FileCommands(self.database, self.files, self.resource_access, self.file_objects)
        self.file_queries = FileQueries(self.database, self.files, self.resource_access)
        self.file_enrollments = FileEnrollmentRelease(self.database, self.resource_grants, self.resource_access)
        self.file_jobs.after_purge = self.file_enrollments.release

    async def close(self) -> None:
        # Each resource gets a close attempt. Native finally scopes preserve
        # earlier close failures in the exception chain if another closer fails.
        try:
            sandbox = getattr(self, 'sandbox', None)
            if sandbox is not None:
                await sandbox.close()
        finally:
            try:
                await self.graph_sdk.close()
            finally:
                try:
                    await self.redis.aclose()
                finally:
                    await self.database.close()
