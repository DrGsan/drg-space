# Notes and pages

Notes use nested pages and editable blocks. Pages support titles, icons, covers, favorites, locking, attachments and sharing. The navigation tree, editor and permission model apply to locally created content as well as imported notes.

## Editing

The block editor supports rich text, inline code, code blocks, lists, headings, tables, columns, links and other supported block types. Markdown is an alternate representation of compatible content. Keep the rich document when a Markdown projection cannot express a feature exactly.

Child pages belong to a hierarchy. Moving and ordering pages preserves identity and updates relationships through versioned operations. Page links and block references follow their supported ownership rules. A collapsed branch or filtered view does not delete its content.

Note databases add typed properties, records, named views, filters and sorting. Their access follows the owning page and space. Duplicating or importing records validates their database relationships instead of copying arbitrary foreign IDs.

### Start a database

On a new private page, type to write a note or select **Table**, **Board**, **List**, **Timeline**, **Calendar** or **Gallery**. The selected view opens first. You can also start from a template or import a file. Saving just a title keeps the choice available and preserves the page address. Pages with content, attachments, child pages or shared editing stay intact. To add a separate database on an editable page, use the database command in the slash menu.

For example, choose **List**, open its view settings, name the view **Notes** and filter for tags that do not contain **Archive**. Save it, reopen settings, change the name to **Archive**, switch the filter to **contains** and create a separate view. Both lists use the same records. Untagged records stay in **Notes**. Adding or removing the exact tag moves a record between the two views.

An individual Markdown export carries the page text. Use the account data archive to transfer database properties, views and records. A CSV from a Notion ZIP does not describe the original tabs or filters.

## Notes assistant

Use the AI button in the note editor to open the composer at the bottom of the note. Answers appear above the input. Use the conversation button to collapse or reopen the transcript, or close the composer when finished. Ask a question or describe what to write, add or revise. The assistant can format sections, lists, inline emphasis and native code blocks. The assistant saves requested edits automatically and reveals the new text in chat and in the visible editor. Ask for an online cover to see Wikimedia Commons photos, then select a photo to apply it and save its attribution. Ask for a follow-up change in the same conversation or open **Page history** from the saved message to restore the previous version. A full rewrite retains existing page shortcuts and attachments. **AI → Use as a source** starts a chat with the current page selected as its reference.

Set `OPENAI_API_KEY` in the server environment and select the local accounts that can use the assistant in **Administration → Notes assistant**. **Select all** selects the accounts shown at the time. Select any new accounts explicitly. To revoke access, uncheck an account and save. **Clear selection** removes access for all accounts you manage after you save. Space uses the OpenAI Responses API with `store: false`, with the provider's normal data controls still applying. **Context for OpenAI** shows the note excerpts included when sending a message. A personal note synced from Notion can be selected as a reference. The assistant works with plain text from personal notes and its own suggested content. Shared notes, locked notes, the secret vault, database entries and attachment contents are outside its scope. [OpenAI data controls](https://developers.openai.com/api/docs/guides/your-data)

## Collaboration and access

Shared editing uses the existing authorization and document synchronization protocol. Reconnection, conflicts and access revocation must preserve local drafts where recovery is possible. Temporary editor state is not permission to publish or write after access has been removed.

Publications, ordinary private pages and secret-vault pages have different access and recovery rules. Check the sharing dialog before publishing. A locked page is protected against ordinary accidental editing; it does not replace account or space authorization.

Use [document import](note-import-formats.md) for exported archives, [Notion synchronization](notion-sync.md) for a linked external source, [sharing](sharing.md) for access options and [secret vault](secret-vault.md) for protected personal content.
