# workflow-management

## Django

### プロジェクトの作成

```bash
django-admin startproject config .
```

### アプリの追加

```bash
python manage.py startapp accounts
```

settings.py

```diff
INSTALLED_APPS = [
    'django.contrib.admin',
    'django.contrib.auth',
    'django.contrib.contenttypes',
    'django.contrib.sessions',
    'django.contrib.messages',
    'django.contrib.staticfiles',
+   'accounts',
]
```

### 初期テーブルの作成

```bash
python manage.py migrate
```

### 管理画面用の静的ファイルを集める

```bash
python manage.py collectstatic --noinput
```

### 管理ユーザーの作成

```bash
python manage.py createsuperuser
```

### テンプレートディレクトリの変更

settings.py

```diff
TEMPLATES = [
    {
        'BACKEND': 'django.template.backends.django.DjangoTemplates',
-       'DIRS': [],
+       'DIRS': [BASE_DIR / 'templates'],
        'APP_DIRS': True,
        'OPTIONS': {
            'context_processors': [
                'django.template.context_processors.request',
                'django.contrib.auth.context_processors.auth',
                'django.contrib.messages.context_processors.messages',
            ],
        },
    },
]
```

### テーブル作成、変更

models.pyに加えた変更を検知してマイグレーションファイルを自動生成

```bash
python manage.py makemigrations
# 特定アプリだけ対象にする場合
python manage.py makemigrations accounts
```

DBに反映

```bash
python manage.py migrate
```


### 独自ユーザーモデルの指定

settings.py

```diff
+ AUTH_USER_MODEL = 'accounts.User'
```


## GitLab

### 初回アクセス

- 初期ユーザー名: `root`
- 初期パスワード: /etc/gitlab/initial_root_password

```bash
grep 'Password:' /etc/gitlab/initial_root_password
```

`/etc/gitlab/initial_root_password`は初回起動から24時間で自動削除される

### ネットワークへの要求を許可

管理者エリア > 設定 > ネットワーク > アウトバウンドリクエスト

1. ウェブフックとインテグレーションからローカルネットワークへの要求を許可するにチェック
2. フックとインテグレーションがアクセスできる、ローカルIPアドレスとドメイン名に追加
3. 変更を保存

### パーソナルアクセストークン

1. アバターメニュー > プロフィールを編集 > アクセス > パーソナルアクセストークン
2. トークンを生成 > レガシートークン
3. トークン名を入力
4. スコープを選択 > api
5. トークンを生成

## GitLab Runner

### 初回設定

接続するGitLab、使用する認証トークン、実行方式を設定

GitLabの管理者エリア > CI/CD > Runner

1. インスタンスランナーを作成
2. タグのないジョブの実行にチェック
3. Runnerを作成
4. Runner認証トークンを確認
5. 下記コマンドを実行

```bash
gitlab-runner register \
  --non-interactive \
  --url "http://gitlab:8081/gitlab" \
  --clone-url "http://gitlab:8081/gitlab" \
  --token "glrt-ここに画面のトークンを貼る" \
  --executor "shell"
```

GitLab Runnerを再起動し、GitLab 管理画面で「オンライン」になったことを確認  
(GitLabの管理者エリア > CI/CD > Runner)