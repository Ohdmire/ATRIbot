import os

from dotenv import load_dotenv

load_dotenv()

osuclientid = os.getenv('OSU_CLIENT_ID')
osuclientsecret = os.getenv('OSU_CLIENT_SECRET')
mongodb_uri = os.getenv('MONGO_URI')
deepseek_key = os.getenv('DEEPSEEK_KEY')
pppclientid = os.getenv('PPP_CLIENT_ID')
pppclientsecret = os.getenv('PPP_CLIENT_SECRET')
osu_token = os.getenv('OSU_TOKEN')
osu_oauth_client_id = os.getenv('OSU_OAUTH_CLIENT_ID') or osuclientid
osu_oauth_client_secret = os.getenv('OSU_OAUTH_CLIENT_SECRET') or osuclientsecret
osu_oauth_redirect_uri = os.getenv('OSU_OAUTH_REDIRECT_URI', '')
render_api_token = os.getenv('RENDER_API_TOKEN', '')
oauth_public_host = os.getenv('OAUTH_PUBLIC_HOST', '127.0.0.1')
oauth_public_port = int(os.getenv('OAUTH_PUBLIC_PORT', '8009') or '0')
studio_wake_urls = [u.strip() for u in os.getenv('STUDIO_WAKE_URLS', '').split(',') if u.strip()]


def _get_bool_env(name, default=False):
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _get_int_env(name, default, min_value=1):
    value = os.getenv(name)
    if value is None or not str(value).strip():
        return default
    try:
        parsed = int(str(value).strip())
    except ValueError:
        return default
    return max(min_value, parsed)


osu_api_rate_limit_per_min = _get_int_env('OSU_API_RATE_LIMIT_PER_MIN', 60, min_value=1)
osu_api_rate_limit_burst = _get_int_env('OSU_API_RATE_LIMIT_BURST', 5, min_value=1)
osu_api_max_concurrency = _get_int_env('OSU_API_MAX_CONCURRENCY', 4, min_value=1)
osu_api_low_priority_reserve = _get_int_env('OSU_API_LOW_PRIORITY_RESERVE', 5, min_value=0)

debug = _get_bool_env('DEBUG')

try:
    with open("translate_prompt.txt", 'r') as f:
        translate_prompt = f.read()
except:
    translate_prompt = ""

# 确保所有必要的配置都已设置
assert osuclientid, "OSU Client ID 未设置"
assert osuclientsecret, "OSU Client Secret 未设置"
assert mongodb_uri, "MongoDB URI 未设置"


print(f"MongoDB URI: {mongodb_uri}")
