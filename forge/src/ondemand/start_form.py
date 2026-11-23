from ondemand.catalog import APPLICATIONS, PLATFORM_NAMES


def render_start_form(application: str, action: str, fields: dict) -> str:
    name = APPLICATIONS[application][0]
    boxes = []
    for platform in APPLICATIONS[application][1]:
        label = PLATFORM_NAMES[platform].split(" ", 1)[1]
        checked = " checked" if platform == "web" else ""
        boxes.append(
            f'<label><input type="checkbox" name="platforms" value="{platform}"{checked}>'
            f'{label}</label>'
        )
    hidden = "".join(f'<input type="hidden" name="{k}" value="{v}">' for k, v in fields.items())
    return (f"<h1>Run {name}</h1><form method=\"post\" action=\"{action}\">"
            f"{hidden}{''.join(boxes)}<button type=\"submit\">Run</button></form>")
