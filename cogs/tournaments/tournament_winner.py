"""Conservative scorecard detection for the tournament-only planner.

Do not use predictions, wagering, raw-stat winners, or old number-only result
records to infer a result. Only trusted, released stadium scorecards are used.
"""
from __future__ import annotations

import re
import unicodedata
from urllib.parse import urlsplit

TRUSTED_AUTHOR = 753191385296928808
WIN_RE = re.compile(
    r"\bwon\s+(?:(?:the\s+)?(?:game|match)\s+)?by\s+([1-9]\d{0,2})\s+(runs?|wickets?)\b",
    re.IGNORECASE,
)


def clean(text):
    value=unicodedata.normalize("NFKD",str(text)).encode("ascii","ignore").decode("ascii")
    return " ".join(re.sub(r"[^a-z0-9]+"," ",value.casefold()).split())


def image_identity(url):
    """Only direct Discord-hosted attachments, never user links or forwards."""
    try:
        u=urlsplit(str(url))
    except ValueError:
        return None
    if u.scheme!="https" or u.netloc not in ("cdn.discordapp.com","media.discordapp.net"):
        return None
    if not u.path.startswith("/attachments/"):
        return None
    return u.path


def direct_scorecard_images(message):
    """Recognize the trusted bot's result scorecard label and direct images.

    Do not inspect references, forwarded snapshots, thumbnails, or text URLs.
    Signed CDN query parameters can change; the immutable attachment path is
    used for identity checks.
    """
    author=getattr(message,"author",None)
    if getattr(author,"id",None)!=TRUSTED_AUTHOR or not getattr(author,"bot",False):
        return []
    if getattr(message,"webhook_id",None) is not None or getattr(message,"guild",None) is None:
        return []
    labels=[getattr(message,"content","") or ""]
    images=[]
    seen=set()
    def add(url,filename):
        identity=image_identity(url)
        if identity and identity not in seen:
            seen.add(identity)
            images.append((url,filename,identity))
    for attachment in getattr(message,"attachments",()) or ():
        filename=getattr(attachment,"filename","") or "scorecard.png"
        labels.append(filename)
        content_type=getattr(attachment,"content_type","") or ""
        if content_type.startswith("image/") or filename.lower().endswith((".png",".jpg",".jpeg",".webp",".bmp",".tif",".tiff",".gif")):
            add(getattr(attachment,"url",None),filename)
    for embed in getattr(message,"embeds",()) or ():
        labels.extend([getattr(embed,"title","") or "",getattr(embed,"description","") or ""])
        footer=getattr(embed,"footer",None)
        labels.append(getattr(footer,"text","") or "")
        image=getattr(embed,"image",None)
        if image:
            original=getattr(image,"url",None)
            proxy=getattr(image,"proxy_url",None)
            add(original if image_identity(original) else proxy,"scorecard.png")
    marker=clean(" ".join(labels))
    if not ("scorecard" in marker or "score card" in marker):
        return []
    return images


def _contains(words, target):
    length=len(target)
    return any(words[i:i+length]==target for i in range(len(words)-length+1))


def strict_result(text,team_a,team_b):
    """Return winner, loser, margin only if OCR states an unambiguous result.

    Exact normalized team names must appear separately. The winning team's
    name must directly precede the explicit win sentence. Never choose the
    closest fuzzy name, infer from scores, or use a tie/abandoned match.
    """
    flat=" ".join(str(text or "").replace("\u200b","").split())
    wins=list(WIN_RE.finditer(flat))
    if len(wins)!=1:
        return None
    match=wins[0]
    before=clean(flat[:match.start()]).split()
    after=clean(flat[match.end():]).split()
    a,b=clean(team_a).split(),clean(team_b).split()
    if not a or not b or a==b or len("".join(a))<2 or len("".join(b))<2:
        return None
    possible=[]
    for winner,loser,win_words,lose_words in ((team_a,team_b,a,b),(team_b,team_a,b,a)):
        if len(before)<len(win_words) or before[-len(win_words):]!=win_words:
            continue
        # The opponent must occur elsewhere, not merely as part of the
        # winner's name (e.g. Wolves vs Moonlight Wolves).
        if not (_contains(before[:-len(win_words)],lose_words) or _contains(after,lose_words)):
            continue
        possible.append((winner,loser))
    if len(possible)!=1:
        return None
    number=int(match.group(1))
    unit="run" if match.group(2).casefold().startswith("run") else "wicket"
    if unit=="wicket" and number>10:
        return None
    if number!=1:
        unit+="s"
    winner,loser=possible[0]
    return winner,loser,f"won by {number} {unit}"


def identify_scorecard(text,candidates):
    """Exactly one active released fixture must match the result sentence."""
    matches=[]
    for stage,fixture in candidates:
        result=strict_result(text,fixture["a"],fixture["b"])
        if result:
            matches.append((stage,fixture,*result))
    return matches[0] if len(matches)==1 else None


def evidence_link(guild_id,channel_id,source_id):
    return f"https://discord.com/channels/{int(guild_id)}/{int(channel_id)}/{int(source_id)}"
