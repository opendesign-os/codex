import hashlib
import hmac

from agent.config.env import env


def sign(message: str) -> str:
    return hmac.new(env.key.get_secret_value().encode(), message.encode(), hashlib.sha256).hexdigest()
