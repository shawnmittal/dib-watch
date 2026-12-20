"""DIB-Watch. Importing any module of this package imports the settings first, and the settings module reads the .env
file before it or anything else looks at the environment (config.load_env). That is the one place the file is read."""
from . import config   # noqa: F401
