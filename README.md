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