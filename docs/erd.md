|テーブル名|日本語名|役割|
|------|------|------|
|upstream_repository|本流リポジトリ|GitLab本流リポジトリの定義。案件Fork元となる正式リポジトリを管理する。|
|process_template|V字モデルテンプレート|V字工程の型。実施する工程の有無や順序の前提となるテンプレートを管理する。|
|process_template_phase|テンプレート工程|テンプレートに属する工程定義。順序、工程種別、差し戻し先を持つ。|
|process_template_phase_output|テンプレート工程成果物定義|各テンプレート工程で必須となるOutputとその判定条件（validation_rule）を定義する。|
|user|ユーザー|アプリ利用者の基本アカウント（DjangoのAUTH_USER_MODEL）。|
|user_external_account|外部アカウント連携|ユーザーとGitLabユーザー、開発サーバーOSユーザー、SSH鍵などの外部連携情報を管理する。|
|project|案件|受注案件の本体。テンプレート適用、Fork情報、案件状態などを管理する。|
|project_member|案件メンバー|案件に対するユーザーの役割（管理者・担当者・確認者など）を管理する。|
|project_phase|案件工程|案件に実体化した工程。状態、開始/完了、現在の申請チェーンなどを管理する。|
|phase_member|工程メンバー|工程単位の担当者・確認者を管理する（案件メンバーより細かい割当が必要な場合）。|
|phase_artifact|工程成果物参照|工程作業中の最新成果物参照（文書版、SHA、MR、ビルド、エビデンス等）。申請前の作業用データ。|
|merge_request_tracking|MR追跡|GitLab上のMRのライフサイクル（作成・マージ・pipeline等）を追跡する。|
|approval_chain|申請チェーン|同一工程内の申請のまとまり。差し戻し時は旧チェーンをクローズし新チェーンを開始する。|
|approval_application|承認申請|申請・承認・却下の意思決定記録。誰が申請し、誰がどう判断したかを保持する。|
|application_snapshot_item|申請スナップショット明細|申請時点の成果物状態を不変で保持する。版、ハッシュ、SHA、MRなどを固定する。|
|update_history|更新履歴（audit_event）|Ticket専用ではない業務横断のイベント履歴。案件・工程・成果物などの業務イベントについて、誰がいつ何をしたかを記録する。project_id/phase_idは関連する場合のみ設定し、entity_type/entity_idで対象を特定する。|
|update_history_detail|更新履歴詳細（entity_field_history）|案件・工程・成果物などから、値の変遷を厳密に追跡する必要がある項目だけを記録する。全テーブル・全項目の変更は記録しない。|
|project_workspace|案件作業領域|開発サーバー上の案件ディレクトリ、clone状態、日次スナップショット、クリーンアップ状態を管理する。|
|integration_job|外部連携ジョブ|GitLab連携、エージェント操作、補償処理などの非同期ジョブの実行状態を管理する。|
|idempotency_record|冪等管理|外部副作用の二重実行を防ぐためのキーと実行結果を保持する。|


- マスタ  
本流リポジトリ、工程テンプレート、テンプレート工程、テンプレート工程成果物
- チケット  
案件、案件メンバー、案件工程、工程メンバー
- 成果物  
工程成果物参照（最新）、申請スナップショット明細（申請時固定）、MR追跡
- 承認  
申請チェーン、承認申請
- 履歴  
更新履歴、更新履歴詳細
- 実行基盤  
外部アカウント連携、案件作業領域、外部連携ジョブ、冪等管理

```mermaid
erDiagram
    UPSTREAM_REPOSITORY ||--o{ PROJECT : "used_by"
    PROCESS_TEMPLATE ||--o{ PROCESS_TEMPLATE_PHASE : "has"
    PROCESS_TEMPLATE ||--o{ PROJECT : "applied_to"
    PROCESS_TEMPLATE_PHASE ||--o| PROCESS_TEMPLATE_PHASE : "reject_to"
    PROCESS_TEMPLATE_PHASE ||--o{ PROCESS_TEMPLATE_PHASE_OUTPUT : "defines"
    PROCESS_TEMPLATE_PHASE ||--o{ PROJECT_PHASE : "instantiates"

    USER ||--o| USER_EXTERNAL_ACCOUNT : "has"
    USER ||--o{ PROJECT : "reports"
    USER ||--o{ PROJECT_MEMBER : "joins"
    USER ||--o{ PHASE_MEMBER : "assigned"
    USER ||--o{ APPROVAL_APPLICATION : "submits_reviews"
    USER ||--o{ PROJECT_WORKSPACE : "owns"
    USER ||--o{ UPDATE_HISTORY : "acts"

    PROJECT ||--o{ PROJECT_MEMBER : "has"
    PROJECT ||--o{ PROJECT_PHASE : "has"
    PROJECT ||--o{ PROJECT_WORKSPACE : "has"
    PROJECT ||--o{ MERGE_REQUEST_TRACKING : "has"
    PROJECT ||--o{ UPDATE_HISTORY : "logged_in"
    PROJECT ||--o{ INTEGRATION_JOB : "triggers"

    PROJECT_PHASE ||--o{ PHASE_MEMBER : "has"
    PROJECT_PHASE ||--o{ PHASE_ARTIFACT : "has"
    PROJECT_PHASE ||--o{ APPROVAL_CHAIN : "has"
    PROJECT_PHASE ||--o{ MERGE_REQUEST_TRACKING : "related"
    PROJECT_PHASE ||--o| APPROVAL_CHAIN : "current_chain"
    PROJECT_PHASE ||--o{ UPDATE_HISTORY : "logged_in"
    PROJECT_PHASE ||--o{ INTEGRATION_JOB : "triggers"

    APPROVAL_CHAIN ||--o{ APPROVAL_APPLICATION : "contains"
    APPROVAL_APPLICATION ||--o{ APPLICATION_SNAPSHOT_ITEM : "freezes"
    APPROVAL_APPLICATION ||--o{ UPDATE_HISTORY : "logged_in"

    UPDATE_HISTORY ||--o{ UPDATE_HISTORY_DETAIL : "may_include"

    UPSTREAM_REPOSITORY {
        uuid id PK
        string name
        string gitlab_url
        int gitlab_project_id UK
        string default_target_namespace
        bool is_active
        datetime created_at
        datetime updated_at
    }

    PROCESS_TEMPLATE {
        uuid id PK
        string name UK
        text description
        bool is_active
        datetime created_at
        datetime updated_at
    }

    PROCESS_TEMPLATE_PHASE {
        uuid id PK
        uuid template_id FK
        int sequence_no
        string phase_type
        uuid reject_to_phase_id FK
    }

    PROCESS_TEMPLATE_PHASE_OUTPUT {
        uuid id PK
        uuid template_phase_id FK
        string output_type
        bool is_required
        json validation_rule
        string display_name
    }

    USER {
        uuid id PK
        string username
        bool is_active
    }

    USER_EXTERNAL_ACCOUNT {
        uuid id PK
        uuid user_id FK
        string gitlab_user_id
        string gitlab_username
        string devserver_username
        text ssh_public_key
        datetime created_at
        datetime updated_at
    }

    PROJECT {
        uuid id PK
        string code UK
        string title
        text description
        string status
        uuid template_id FK
        uuid upstream_repository_id FK
        string target_namespace
        string forked_url
        int forked_project_id
        string base_commit_sha
        uuid reporter_id FK
        date due_date
        datetime created_at
        datetime updated_at
    }

    PROJECT_MEMBER {
        uuid id PK
        uuid project_id FK
        uuid user_id FK
        string role
        datetime created_at
    }

    PROJECT_PHASE {
        uuid id PK
        uuid project_id FK
        uuid template_phase_id FK
        string phase_type
        int sequence_no
        string status
        uuid current_chain_id FK
        datetime started_at
        datetime completed_at
        date due_date
        datetime created_at
        datetime updated_at
    }

    PHASE_MEMBER {
        uuid id PK
        uuid phase_id FK
        uuid user_id FK
        string role
    }

    PHASE_ARTIFACT {
        uuid id PK
        uuid phase_id FK
        string output_type
        string alfresco_node_id
        string version_id
        string content_hash
        string commit_sha
        int pipeline_id
        string pipeline_url
        string artifact_uri
        string artifact_hash
        int mr_iid
        string mr_url
        int target_project_id
        string status
        json metadata
        uuid updated_by_id FK
        datetime created_at
        datetime updated_at
    }

    MERGE_REQUEST_TRACKING {
        uuid id PK
        uuid project_id FK
        uuid phase_id FK
        string purpose
        int source_project_id
        int target_project_id
        int mr_iid
        string mr_url
        string head_commit_sha
        string status
        int pipeline_id
        string pipeline_url
        string artifact_uri
        datetime merged_at
        datetime created_at
        datetime updated_at
    }

    APPROVAL_CHAIN {
        uuid id PK
        uuid phase_id FK
        int cycle
        string status
        string closed_reason
        datetime opened_at
        datetime closed_at
    }

    APPROVAL_APPLICATION {
        uuid id PK
        uuid chain_id FK
        int application_no
        string status
        uuid submitted_by_id FK
        datetime submitted_at
        text comment
        uuid reviewed_by_id FK
        datetime reviewed_at
        text review_comment
        string target_commit_sha
    }

    APPLICATION_SNAPSHOT_ITEM {
        uuid id PK
        uuid application_id FK
        string output_type
        string kind
        string version_id
        string content_hash
        string commit_sha
        string artifact_uri
        string artifact_hash
        int pipeline_id
        int mr_iid
        string mr_url
        string reference
        json parsed_metadata
        datetime created_at
    }

    UPDATE_HISTORY {
        bigint id PK
        uuid project_id FK
        uuid phase_id FK
        uuid application_id FK
        uuid actor_id FK
        string actor_type
        string action
        string entity_type
        string entity_id
        text comment
        json detail
        string request_id
        datetime created_at
    }

    UPDATE_HISTORY_DETAIL {
        bigint id PK
        string entity_type
        string entity_id
        string field_name
        text old_value
        text new_value
        uuid changed_by_id FK
        bigint update_history_id FK
        datetime created_at
    }

    PROJECT_WORKSPACE {
        uuid id PK
        uuid project_id FK
        uuid user_id FK
        string host
        string path
        string provision_status
        datetime last_daily_snapshot_at
        datetime cleaned_up_at
        json metadata
        datetime created_at
        datetime updated_at
    }

    INTEGRATION_JOB {
        uuid id PK
        string job_type
        uuid project_id FK
        uuid phase_id FK
        uuid application_id FK
        json payload
        string status
        int attempt_count
        text last_error
        datetime created_at
        datetime updated_at
    }

    IDEMPOTENCY_RECORD {
        uuid id PK
        string scope
        string key
        string status
        json result
        datetime created_at
        datetime expires_at
    }
```

### 履歴の記録方針

- `update_history`（`audit_event`相当）は案件・工程・成果物などに共通する業務イベントの履歴であり、Ticket専用の履歴ではない。案件や工程に紐づかないイベントも `entity_type` / `entity_id` で対象を示せる。
- `update_history_detail`（`entity_field_history`相当）には、「いつ、どの項目が、何から何へ変わったか」を厳密に追跡する必要がある項目だけを記録する。追跡対象は明示的に選定し、全テーブル・全項目を対象にしない。
- 表示順やUI設定、更新のたびに変わるだけの `updated_at`、下書きの細かな一時保存は項目履歴の対象外とする。
- 承認コメントは `approval_application` 等の正規データに保持し、項目変更履歴へ重複記録しない。
- UIで「チケット」と呼ぶ場合も、記録対象の実体は `project` / `project_phase` として扱う。承認以外の更新をすべて項目変更履歴へ記録するものではない。