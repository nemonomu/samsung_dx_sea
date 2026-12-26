"""Create a missing local config safely and detect the shipped example values."""
import ast
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
CONFIG = PROJECT_ROOT / 'config.py'
SITE_CONFIG = Path(__file__).with_name('config.py')
EXAMPLE = Path(__file__).with_name('walmart-config.example.py')
PLACEHOLDERS = {'your-database-host.com', 'your_database_name', 'your_username', 'your_password'}


def main():
    config = CONFIG
    if not config.exists() and SITE_CONFIG.is_file():
        config = SITE_CONFIG
    if not config.exists():
        try:
            example = EXAMPLE.read_text(encoding='utf-8-sig')
            with config.open('x', encoding='utf-8') as stream:
                stream.write(example)
        except FileExistsError:
            pass
        except (OSError, UnicodeError) as exc:
            print(f'[ERROR] Cannot create config.py ({type(exc).__name__}).', file=sys.stderr)
            return 2
    try:
        tree = ast.parse(config.read_text(encoding='utf-8-sig'), filename=str(config))
    except (OSError, SyntaxError, UnicodeError) as exc:
        print(f'[ERROR] Cannot read config.py ({type(exc).__name__}).', file=sys.stderr)
        return 2
    for node in tree.body:
        if not isinstance(node, ast.Assign) or not any(
                isinstance(target, ast.Name) and target.id == 'DB_CONFIG' for target in node.targets):
            continue
        if isinstance(node.value, ast.Dict) and any(
                isinstance(value, ast.Constant) and isinstance(value.value, str)
                and value.value in PLACEHOLDERS for value in node.value.values):
            print(f'[ERROR] Walmart TV config.py has example DB values: {config}', file=sys.stderr)
            print('Set the real DB connection values locally in this file, then rerun.', file=sys.stderr)
            return 2
        return 0
    return 0


if __name__ == '__main__':
    sys.exit(main())
