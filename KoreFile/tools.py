"""File capability descriptions and deterministic test contracts shared by Agent2 and the lab."""
from dataclasses import dataclass, field

FILE   = "Absolute workspace path such as /reports/brief.txt, or a path relative to the current directory."
FOLDER = "Directory such as /inbox at the workspace root or inbox in the current directory."
SEARCH = "Directory to search. Use / for the workspace root or leave empty for the current directory."
WORDS  = "Case-insensitive filename fragments. All fragments must match. Use [] for every name."


@dataclass(frozen=True)
class Tool:
    purpose: str
    parameters: dict[str, str] = field(default_factory=dict)
    writes: bool = False
    prompt: str = ""
    example: dict = field(default_factory=dict)
    expected: str = ""


TOOLS = {
    "file_pwd": Tool("Return the current absolute workspace directory. The datauser root is /.",
                     prompt="Show my current working directory in the file workspace.", expected="/"),
    "file_cd": Tool("Change this conversation's working directory.", {"path": FOLDER},
                    prompt="Change my current workspace directory to /inbox.",
                    example={"path": "inbox"}, expected="Current directory: /inbox"),
    "file_ls": Tool("List immediate files and directories without recursion.", {"path": SEARCH},
                    prompt="List the immediate files and subdirectories inside the inbox folder in the workspace root.",
                    example={"path": "inbox"}, expected="/inbox/receipt.txt"),
    "folder_ls": Tool("List only immediate subdirectories, with a count and pagination.",
                      {"path": SEARCH, "include_hidden": "Include dot folders.", "offset": "Start here, counting from zero.",
                       "limit": "Page size, at most 200."},
                      prompt="List only the immediate subfolders of /inbox and give the folder count.",
                      example={"path": "inbox"}, expected="/inbox/archive/"),
    "file_read": Tool("Read a text file in the workspace.", {"path": FILE, "max_chars": "Maximum characters to read."},
                      prompt="Read the text file brief.txt in the workspace root and show me its contents.",
                      example={"path": "brief.txt"}, expected="Weather station 47"),
    "file_write": Tool("Create or overwrite a text file when explicitly requested.",
                       {"path": FILE, "content": "Text to write. Supports {working_data:key}."}, writes=True,
                       prompt="Write exactly 'Ready for review' to a new file called status.txt in the workspace root.",
                       example={"path": "status.txt", "content": "Ready for review"}, expected="Ready for review"),
    "file_append": Tool("Append text to a workspace file without replacing existing content.",
                        {"path": FILE, "content": "Text to append. A final newline is added if missing."}, writes=True,
                        prompt="Append the single line 'Checked' to notes.txt in the workspace root. Preserve the existing lines.",
                        example={"path": "notes.txt", "content": "Checked"}, expected="Original line\nChecked"),
    "folder_create": Tool("Create a directory and missing parents.", {"path": FOLDER}, writes=True,
                          prompt="Create a directory named reports in the workspace root.",
                          example={"path": "reports"}, expected="/reports"),
    "folder_exists": Tool("Check the filesystem to determine whether a directory exists. Returns yes or no.",
                          {"path": FOLDER}, prompt="Check whether the inbox directory exists at the workspace root. Just tell me yes or no.",
                          example={"path": "inbox"}, expected="yes"),
    "file_find": Tool("Search recursively for files by name.", {"keywords": WORDS, "search_root": SEARCH},
                      prompt="Find files with receipt in their names anywhere under the workspace root.",
                      example={"keywords": ["receipt"]}, expected="/inbox/receipt.txt"),
    "folder_find": Tool("Search recursively for directories by name.", {"keywords": WORDS, "search_root": SEARCH},
                        prompt="Find directories with archive in their names anywhere under the workspace root.",
                        example={"keywords": ["archive"]}, expected="/inbox/archive"),
    # A real conversation's Working Data must never be visible in a disposable test.
    "file_write_from_working_data": Tool("Write a named Working Data item directly to a workspace file.",
                                        {"path": FILE, "working_data_name": "Name of the stored value."}, writes=True),
}
