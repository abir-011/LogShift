from django.contrib import admin
from django.contrib.auth.models import Group, User

# Users and roles are managed on LogShift's Users page, which audits every
# change and protects the last superadmin. Django admin would bypass both.
for model in (User, Group):
    if admin.site.is_registered(model):
        admin.site.unregister(model)
