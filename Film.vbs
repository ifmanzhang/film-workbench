' Film -- silent launcher (ASCII only, no BOM needed)
' Finds a usable Python 3.11+ with PyQt6 and runs main.py with no console window.
' Search order: .venv in this folder, the Python launcher (pyw -3), pythonw on PATH.

Option Explicit
Dim fso, sh, dir, script, folder, pathPy, candidates, candidate, exitCode, anyPython

Set fso = CreateObject("Scripting.FileSystemObject")
Set sh  = CreateObject("WScript.Shell")
dir = fso.GetParentFolderName(WScript.ScriptFullName)

script = dir & "\main.py"
If Not fso.FileExists(script) Then
    MsgBox "main.py not found:" & vbCrLf & script, vbCritical, "Film startup failed"
    WScript.Quit 1
End If

candidates = Quoted(dir & "\.venv\Scripts\pythonw.exe") & "|pyw.exe -3"
' Walk PATH here: the shell stops searching at a stray quote and only sees the first match.
For Each folder In Split(sh.ExpandEnvironmentStrings("%PATH%"), ";")
    folder = Trim(Replace(folder, """", ""))
    If folder <> "" Then
        pathPy = fso.BuildPath(folder, "pythonw.exe")
        If fso.FileExists(pathPy) And InStr(1, candidates, Quoted(pathPy), vbTextCompare) = 0 Then
            candidates = candidates & "|" & Quoted(pathPy)
        End If
    End If
Next
anyPython = False

For Each candidate In Split(candidates, "|")
    exitCode = ProbePython(candidate)
    If exitCode = 0 Then
        LaunchFilm candidate
        WScript.Quit 0
    End If
    ' 10 and 11 come from the probe itself, so a real interpreter answered.
    If exitCode = 10 Or exitCode = 11 Then anyPython = True
Next

If anyPython Then
    MsgBox "Python was found, but it is older than 3.11 or PyQt6 is missing." & vbCrLf & vbCrLf & _
           "Open a terminal in this folder and run:" & vbCrLf & _
           "py -3 -m pip install -r requirements.txt", _
           vbCritical, "Film startup failed"
Else
    MsgBox "Python was not found." & vbCrLf & vbCrLf & _
           "Install Python 3.11 or later from https://www.python.org/downloads/" & vbCrLf & _
           "then run in this folder:" & vbCrLf & _
           "py -3 -m pip install -r requirements.txt", _
           vbCritical, "Film startup failed"
End If
WScript.Quit 2

Function Quoted(path)
    Quoted = """" & path & """"
End Function

' Returns 0 = usable, 10 = too old, 11 = PyQt6 missing, anything else = cannot run.
Function ProbePython(command)
    Dim code
    code = "import sys, importlib.util as u; " & _
           "sys.exit(10 if sys.version_info < (3, 11) else 0 if u.find_spec('PyQt6') else 11)"
    ProbePython = -1
    On Error Resume Next
    ProbePython = sh.Run(command & " -c """ & code & """", 0, True)
    If Err.Number <> 0 Then ProbePython = -1
    On Error GoTo 0
End Function

Sub LaunchFilm(command)
    On Error Resume Next
    sh.Run command & " """ & script & """", 0, False
    If Err.Number <> 0 Then
        MsgBox "Failed to start Python:" & vbCrLf & _
               "Cmd: " & command & " """ & script & """" & vbCrLf & _
               "Err: " & Err.Description & " (0x" & Hex(Err.Number) & ")", _
               vbCritical, "Film startup failed"
        WScript.Quit 2
    End If
End Sub
