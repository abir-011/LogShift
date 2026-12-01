from .models import UserPreference


def theme_preference(request):
    """
    Expose the signed-in user's theme choice to every template as
    `theme_pref` ("light", "dark" or "system").
    """
    theme = UserPreference.DEFAULT_THEME
    user = getattr(request, "user", None)

    if user is not None and user.is_authenticated:
        theme = (
            UserPreference.objects.filter(user=user)
            .values_list("theme", flat=True)
            .first()
            or theme
        )

    return {"theme_pref": theme}
