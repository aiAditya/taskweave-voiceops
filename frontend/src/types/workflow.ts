export type WorkflowStatus =
  | "PLANNING"
  | "NEEDS_CLARIFICATION"
  | "AWAITING_APPROVAL"
  | "APPROVED"
  | "EXECUTED"
  | "REJECTED"
  | "FAILED";

export type DeliveryStatus = "DELIVERED" | "PARTIAL" | "DAMAGED" | "REFUSED";
export type DeliveryCondition = "GOOD" | "DAMAGED" | "PARTIAL" | "REFUSED";
export type TaskPriority = "LOW" | "MEDIUM" | "HIGH" | "URGENT";
export type TaskStatus = "OPEN" | "IN_PROGRESS" | "DONE";
export type NotificationChannel = "IN_APP_ALERT" | "EMAIL_SIMULATED" | "SLACK_SIMULATED";
export type NotificationSeverity = "INFO" | "WARNING" | "HIGH" | "CRITICAL";

export interface DemoSession {
  session_id: string;
  created_at: string;
  expires_at: string;
  max_workflows: number;
  workflows_used: number;
}

export interface Customer {
  customer_id: string;
  name: string;
  tier: "ENTERPRISE" | "STANDARD";
  account_manager_id: string;
  sla_hours: number;
}

export interface Order {
  order_id: string;
  order_code: string;
  customer_id: string;
  customer_name: string;
  expected_quantity: number;
  unit: string;
  item_summary: string;
  scheduled_date: string;
  status: string;
}

export interface TeamMember {
  member_id: string;
  name: string;
  role: string;
  department: string;
  email: string;
}

export interface DeliveryRecordDraft {
  order_id: string;
  order_code: string;
  customer_id: string;
  customer_name: string;
  status: DeliveryStatus;
  expected_quantity: number;
  delivered_quantity: number | null;
  discrepancy_quantity: number;
  condition: DeliveryCondition;
  notes: string;
}

export interface FollowUpTaskDraft {
  title: string;
  description: string;
  assignee_id: string;
  priority: TaskPriority;
  due_hours_from_now: number;
}

export interface NotificationDraft {
  recipient_id: string;
  channel: NotificationChannel;
  severity: NotificationSeverity;
  subject: string;
  message: string;
}

export interface ProposedActionPlan {
  transcript: string;
  confidence_score: number;
  clarification_needed: boolean;
  clarification_questions: string[];
  validation_warnings: string[];
  delivery_record: DeliveryRecordDraft | null;
  follow_up_tasks: FollowUpTaskDraft[];
  notifications: NotificationDraft[];
}

export interface ToolTraceEntry {
  tool: string;
  args: Record<string, unknown>;
  duration_ms: number;
}

export interface ValidationIssue {
  code: string;
  message: string;
  field: string | null;
  blocking: boolean;
}

export interface ValidationResult {
  valid: boolean;
  blocking_errors: ValidationIssue[];
  policy_additions: string[];
  warnings: string[];
}

export interface PlanValidationPreview {
  normalized_plan: ProposedActionPlan;
  validation_result: ValidationResult;
}

export interface WorkflowRun {
  workflow_id: string;
  status: WorkflowStatus;
  input_type: "VOICE" | "TEXT";
  voice_clarification_received: boolean;
  detected_languages: Array<"en" | "hi" | "mr" | "kn" | "te" | "und">;
  initial_voice_timing: { planning_ms: number; validation_ms: number } | null;
  transcript: string;
  raw_instruction: string | null;
  clarifications: string[];
  confidence_score: number;
  clarification_needed: boolean;
  clarification_questions: string[];
  validation_warnings: string[];
  validation_result: ValidationResult | null;
  plan_version: number;
  plan_hash: string;
  proposed_plan: ProposedActionPlan | null;
  approved_plan: ProposedActionPlan | null;
  tool_trace: ToolTraceEntry[];
  error_message: string | null;
  created_at: string;
  executed_at: string | null;
}

export interface ExecutionResult {
  workflow_id: string;
  status: WorkflowStatus;
  idempotent_replay: boolean;
  created_records: {
    delivery_id: string | null;
    task_ids: string[];
    notification_ids: string[];
    audit_log_id: string;
  };
  executed_at: string;
  approval_ms: number | null;
}

export interface DeliveryRecord extends DeliveryRecordDraft {
  delivery_id: string;
  workflow_id: string;
  created_at: string;
}

export interface FollowUpTask {
  task_id: string;
  workflow_id: string;
  delivery_id: string | null;
  title: string;
  description: string;
  assignee_id: string;
  priority: TaskPriority;
  status: TaskStatus;
  due_at: string;
  created_at: string;
}

export interface NotificationRecord {
  notification_id: string;
  workflow_id: string;
  recipient_id: string;
  channel: NotificationChannel | "SLACK";
  severity: NotificationSeverity;
  subject: string;
  message: string;
  status: string;
  created_at: string;
  dispatch_attempts?: number | null;
  delivery_updated_at?: string | null;
  next_attempt_at?: string | null;
  sending_since?: string | null;
}

export interface SlackDispatchResult {
  notification_id: string;
  status: "PENDING" | "SENT" | "FAILED" | "UNKNOWN";
  attempts: number;
  next_attempt_at: string | null;
  error_code: string | null;
}

export interface AuditLog {
  audit_id: string;
  workflow_id: string;
  actor: string;
  action: string;
  created_entity_ids: Record<string, unknown>;
  created_at: string;
}

export interface ReferenceData {
  slack_live_enabled: boolean;
  customers: Customer[];
  orders: Order[];
  team_members: TeamMember[];
}
