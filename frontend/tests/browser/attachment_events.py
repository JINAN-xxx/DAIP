"""File transfers at the conversation boundary, including browser default handling."""


async def transfer(target, kind, *names):
    return await target.evaluate(
        """(node, {kind, names}) => {
            const data = new DataTransfer()
            for (const name of names) {
                data.items.add(new File(['fixture'], name, {type: 'text/plain'}))
            }
            if (!names.length) data.setData('text/plain', '普通文本')
            const options = {bubbles: true, cancelable: true}
            const event = kind === 'paste'
                ? new ClipboardEvent(kind, {...options, clipboardData: data})
                : new DragEvent(kind, {...options, dataTransfer: data})
            node.dispatchEvent(event)
            return event.defaultPrevented
        }""",
        {'kind': kind, 'names': names},
    )
