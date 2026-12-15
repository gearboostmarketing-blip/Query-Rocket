"""Amazon SES (API v2) for domains and sending. The keys are the agency's; clients never touch AWS."""
from core import conf

_client = None  # tests replace this with a fake


def client():
    global _client
    if _client is not None:
        return _client
    import boto3
    return boto3.client("sesv2", region_name=conf.get("AWS_REGION") or "us-east-1",
                        aws_access_key_id=conf.get("AWS_ACCESS_KEY_ID"), aws_secret_access_key=conf.get("AWS_SECRET_ACCESS_KEY"))


def configured():
    return bool(conf.get("AWS_ACCESS_KEY_ID") and conf.get("AWS_SECRET_ACCESS_KEY"))


CONFIG_SET = "query-rocket"


def create_identity(domain):
    """Start verifying a domain. Returns the 3 DKIM tokens to publish as CNAMEs."""
    try:
        r = client().create_email_identity(EmailIdentity=domain, ConfigurationSetName=CONFIG_SET)
    except Exception as exc:
        if "AlreadyExists" not in exc.__class__.__name__ and "already exists" not in str(exc):
            raise
        r = client().get_email_identity(EmailIdentity=domain)
    return (r.get("DkimAttributes") or {}).get("Tokens", [])


def verified(domain):
    r = client().get_email_identity(EmailIdentity=domain)
    return bool(r.get("VerifiedForSendingStatus")), (r.get("DkimAttributes") or {}).get("Status", "")


def send(from_addr, to_addr, subject, html, text, unsubscribe_url, reply_to="", tags=None):
    headers = [{"Name": "List-Unsubscribe", "Value": f"<{unsubscribe_url}>"},
               {"Name": "List-Unsubscribe-Post", "Value": "List-Unsubscribe=One-Click"}]
    kw = {"FromEmailAddress": from_addr, "Destination": {"ToAddresses": [to_addr]}, "ConfigurationSetName": CONFIG_SET,
          "Content": {"Simple": {"Subject": {"Data": subject[:200], "Charset": "UTF-8"},
                                 "Body": {"Html": {"Data": html, "Charset": "UTF-8"}, "Text": {"Data": text, "Charset": "UTF-8"}},
                                 "Headers": headers}},
          "EmailTags": [{"Name": k, "Value": str(v)} for k, v in (tags or {}).items()]}
    if reply_to:
        kw["ReplyToAddresses"] = [reply_to]
    return client().send_email(**kw)["MessageId"]
