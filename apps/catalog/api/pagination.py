from apps.kernel.api.pagination import DefaultCursorPagination


class CatalogCursorPagination(DefaultCursorPagination):
    """Cursor pagination whose ordering comes from the view's validated `?ordering=`.

    The view sets `resolved_ordering` (a tuple such as `("-name",)`) while building its queryset;
    `id` is always appended as the tie-breaker.
    """

    def get_ordering(self, request, queryset, view):
        ordering = tuple(getattr(view, "resolved_ordering", None) or (self.ordering,))
        return (*ordering, "id")
