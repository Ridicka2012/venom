Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)
Set shell = CreateObject("WScript.Shell")
shell.CurrentDirectory = dir

If fso.FileExists(dir & "\runtime\pythonw.exe") Then
  shell.Run """" & dir & "\runtime\pythonw.exe"" -m hvac_cad.main", 0, False
  WScript.Quit 0
End If

If fso.FileExists(dir & "\HVAC_CAD_MVP.bat") Then
  shell.Run """" & dir & "\HVAC_CAD_MVP.bat""", 1, False
  WScript.Quit 0
End If

MsgBox ChrW(1057) & ChrW(1085) & ChrW(1072) & ChrW(1095) & ChrW(1072) & ChrW(1083) & ChrW(1072) & " " & ChrW(1087) & ChrW(1086) & ChrW(1083) & ChrW(1085) & ChrW(1086) & ChrW(1089) & ChrW(1090) & ChrW(1100) & ChrW(1102) & " " & ChrW(1088) & ChrW(1072) & ChrW(1089) & ChrW(1087) & ChrW(1072) & ChrW(1082) & ChrW(1091) & ChrW(1081) & ChrW(1090) & ChrW(1077) & " " & ChrW(1072) & ChrW(1088) & ChrW(1093) & ChrW(1080) & ChrW(1074) & " " & "H" & "V" & "A" & "C" & "_" & "C" & "A" & "D" & "_" & "M" & "V" & "P" & "." & "z" & "i" & "p" & " " & ChrW(1074) & " " & ChrW(1086) & ChrW(1090) & ChrW(1076) & ChrW(1077) & ChrW(1083) & ChrW(1100) & ChrW(1085) & ChrW(1091) & ChrW(1102) & " " & ChrW(1087) & ChrW(1072) & ChrW(1087) & ChrW(1082) & ChrW(1091) & "!", 16, "HVAC CAD MVP"
WScript.Quit 1
