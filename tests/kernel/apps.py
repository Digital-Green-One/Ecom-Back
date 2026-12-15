from django.apps import AppConfig


class KernelTestsConfig(AppConfig):
    """Test-only app holding throwaway models for kernel tests (installed by test settings only).

    It has no migrations: pytest-django creates its tables with syncdb behaviour.
    """

    name = "tests.kernel"
    label = "kernel_tests"
    default_auto_field = "django.db.models.BigAutoField"
