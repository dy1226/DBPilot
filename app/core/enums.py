"""Domain enums for intent, complexity, strategy, retrieval and risk."""

from enum import Enum


class AppEnv(str, Enum):
    DEVELOPMENT = "development"
    TESTING = "testing"
    PRODUCTION = "production"


class IntentLabel(str, Enum):
    METRIC_QUERY = "metric_query"
    FAULT_DIAGNOSIS = "fault_diagnosis"
    CLARIFICATION = "clarification"
    KNOWLEDGE_QA = "knowledge_qa"
    OPERATION_REQUEST = "operation_request"
    OUT_OF_SCOPE = "out_of_scope"


class RetrievalStrategy(str, Enum):
    DIRECT = "direct"
    SINGLE = "single"
    AGENT = "agent"
    REFUSE = "refuse"


class QueryComplexity(str, Enum):
    SIMPLE = "simple"
    SINGLE_HOP = "single_hop"
    MULTI_HOP = "multi_hop"
    TOOL_REQUIRED = "tool_required"
    OUT_OF_SCOPE = "out_of_scope"


class ToolRisk(str, Enum):
    READ = "read"
    WRITE = "write"
    DESTRUCTIVE = "destructive"
    EXTERNAL = "external"


class DocumentCategory(str, Enum):
    FAQ = "faq"
