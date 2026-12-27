"""供本机 Codex 读写公开研究进展。不会调用模型、调度实验或执行留言。"""
from argparse import ArgumentParser
import json
import sys

from evoquant.services.research_log import ResearchLog
from evoquant.services.paper_reports import PaperReports
from evoquant.storage import PostgreSQLStore


def main(argv: list[str] | None = None) -> None:
    parser = ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='action', required=True)
    commands.add_parser('list')
    commands.add_parser('feedback').add_argument('strategy')
    show = commands.add_parser('show')
    show.add_argument('id')
    show.add_argument('--after', type=int, default=0)
    new = commands.add_parser('create')
    new.add_argument('--title', required=True)
    post = commands.add_parser('post')
    post.add_argument('id')
    post.add_argument('--kind', default='progress', help='例如 plan、finding、decision、summary')
    post.add_argument('--reply-to', type=int)
    for command in (new, post):
        command.add_argument('--author', default='Codex')
        command.add_argument('--text', help='省略时从标准输入读取正文')
    args = parser.parse_args(argv)
    store = PostgreSQLStore(read_only=args.action in ('list', 'show', 'feedback'))
    book = ResearchLog(store)
    try:
        if args.action == 'list':
            data = book.topics()
        elif args.action == 'feedback':
            data = PaperReports(store).feedback(args.strategy)
        elif args.action == 'show':
            data = book.read(args.id, args.after)
        else:
            text = args.text if args.text is not None else sys.stdin.read()
            if args.action == 'create':
                data = book.create(args.title, text, args.author)
            else:
                data = book.append(args.id, args.kind, args.author, text, args.reply_to)
        json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write('\n')
    except (KeyError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))
    finally:
        store.close()


if __name__ == '__main__':
    main()
