"""Trusted PHP image recipe. Project files never enter the Docker build context."""

import base64
import re


PHP_RUN = ("apache2", "-f", "/etc/apache2/autoyou.conf", "-DFOREGROUND")
PHP_VERSIONS = ("8.4", "8.5", "8.3", "8.2")
PHP_VERSION = re.compile(r"(8\.[2-5])(?:\.\d{1,3})?")
PHP_RECIPE_LABEL = "com.autoyou.app-builder.php-recipe"
LARAVEL_APP_KEY = re.compile(r"base64:[A-Za-z0-9+/]{43}=")
LARAVEL_INITIALIZE = """
mkdir -p bootstrap/cache storage/framework/cache/data storage/framework/sessions storage/framework/views storage/logs
if [ "$DB_CONNECTION" = sqlite ] && [ ! -e "$DB_DATABASE" ]; then
    touch "$DB_DATABASE"
fi
"""

APACHE_CONFIG = r"""
ServerRoot "/etc/apache2"
ServerName localhost
Listen ${PORT}
PidFile /tmp/autoyou-apache.pid
DefaultRuntimeDir /tmp
ErrorLog /proc/self/fd/2
IncludeOptional /etc/apache2/mods-enabled/*.load
IncludeOptional /etc/apache2/mods-enabled/*.conf
User "#1000"
Group "#1000"
ServerTokens Prod
ServerSignature Off
TraceEnable Off
StartServers 1
MinSpareServers 1
MaxSpareServers 3
MaxRequestWorkers 12
DocumentRoot "${AUTOYOU_PHP_DOCUMENT_ROOT}"
<Directory />
    Require all denied
</Directory>
<Directory "${AUTOYOU_PHP_DOCUMENT_ROOT}">
    Options FollowSymLinks
    AllowOverride None
    Require all granted
    DirectoryIndex index.php index.html
    FallbackResource /index.php
    CGIPassAuth On
    php_flag display_errors Off
    php_admin_flag expose_php Off
    <FilesMatch "(?i)\.(?:php|phtml)$">
        SetHandler application/x-httpd-php
    </FilesMatch>
    <FilesMatch "(?i)^(?:\.|composer\.(?:json|lock)$|auth\.json$)|\.(?:phar|sql|sqlite[0-9]*|db)(?:[.-].*)?$">
        Require all denied
    </FilesMatch>
</Directory>
"""


def php_image_recipe(version: str, *, node_assets: bool) -> str:
    if not PHP_VERSION.fullmatch(version):
        raise ValueError("Unsupported PHP image version")
    base = f"php:{version}-apache-bookworm"
    config = base64.b64encode(APACHE_CONFIG.encode("ascii")).decode("ascii")
    node = """COPY --from=node:22-bookworm-slim /usr/local/bin/node /usr/local/bin/node
COPY --from=node:22-bookworm-slim /usr/local/lib/node_modules/npm /usr/local/lib/node_modules/npm
RUN ln -s ../lib/node_modules/npm/bin/npm-cli.js /usr/local/bin/npm
""" if node_assets else ""
    return f"""FROM {base} AS extensions
RUN apt-get update && apt-get install -y --no-install-recommends \
    libicu-dev libpq-dev libzip-dev libfreetype6-dev libjpeg62-turbo-dev libpng-dev \
    && docker-php-ext-configure gd --with-freetype --with-jpeg \
    && docker-php-ext-install -j2 bcmath gd intl mysqli pdo_mysql pdo_pgsql zip
FROM {base}
RUN apt-get update && apt-get install -y --no-install-recommends \
    git unzip libicu72 libpq5 libzip4 libfreetype6 libjpeg62-turbo libpng16-16 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=extensions /usr/local/lib/php/extensions/ /usr/local/lib/php/extensions/
COPY --from=extensions /usr/local/etc/php/conf.d/ /usr/local/etc/php/conf.d/
COPY --from=composer:2 /usr/bin/composer /usr/local/bin/composer
{node}RUN printf '%s' '{config}' | base64 -d > /etc/apache2/autoyou.conf
"""
