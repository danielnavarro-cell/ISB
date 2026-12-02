"""Server-controlled optional features. Device absence is a normal configuration."""
import os
from workflow_runtime import public_demo_only


def healthypi_enabled(config=None):
    """Default off; browser/session/query state cannot enable local USB.

    Local reactivation: IMPULSO_ENABLE_HEALTHYPI=true, or the server secret
    impulso.features.healthypi_enabled=true. Public/Cloud restriction wins.
    This function never imports a serial library or enumerates devices.
    """
    config=config or {}
    value=os.getenv('IMPULSO_ENABLE_HEALTHYPI',config.get('features',{}).get('healthypi_enabled',False))
    enabled=value is True or str(value).strip().lower() in ('true','1','yes')
    return enabled and not public_demo_only(config) and not bool(os.getenv('STREAMLIT_SHARING_MODE'))
