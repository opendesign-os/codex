import os
from pathlib import PurePosixPath, PureWindowsPath

from pydantic import BaseModel, ConfigDict, Field, SecretStr


def _docker(path: str) -> str:
    windows = PureWindowsPath(path)
    if not windows.drive.endswith(":"):
        return PurePosixPath(path).as_posix()
    return PurePosixPath("/run/desktop/mnt/host", windows.drive[0].lower(), *windows.parts[1:]).as_posix()


class Env(BaseModel):
    model_config = ConfigDict(frozen=True, str_strip_whitespace=True, hide_input_in_errors=True)

    token: SecretStr = Field(validation_alias="API_KEY", min_length=32)
    key: SecretStr = Field(validation_alias="OPEN_SANDBOX_API_KEY")
    mount: str = Field(validation_alias="SANDBOX_MOUNT_PATH")

    @property
    def host(self) -> str:
        return _docker(self.mount)


env = Env.model_validate(dict(os.environ))
