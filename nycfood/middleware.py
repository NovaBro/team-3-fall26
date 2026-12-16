from django.utils.cache import add_never_cache_headers


class NoStoreForSignedInUsersMiddleware:
    """Keep pages built for a signed-in user out of the browser's back/forward cache.

    Without this, pressing Back after logging out redisplays the previous
    user's profile and other personal pages from cache (Testing Party #174).
    The check runs once the view has finished, so the response to a logout
    itself, which is already anonymous, is left alone.
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        user = getattr(request, "user", None)
        if user is not None and user.is_authenticated:
            add_never_cache_headers(response)
        return response
