#define _UNICODE
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <strsafe.h>
#include <wchar.h>

#define CAP 32768
static WCHAR root[CAP], python[CAP], boot[CAP], line[CAP];
static int fail(const WCHAR *reason, DWORD code) {
    WCHAR message[700];
    StringCchPrintfW(message,700,L"%s\n\nWindows error: %lu", reason,(unsigned long)code);
    MessageBoxW(NULL,message,L"Keenetic Manager Preview",MB_OK|MB_ICONERROR);
    return 1;
}
int WINAPI wWinMain(HINSTANCE inst,HINSTANCE prev,PWSTR args,int show) {
    (void)inst;(void)prev;(void)args;(void)show;
    DWORD n=GetModuleFileNameW(NULL,root,CAP);
    WCHAR *slash;
    if(!n || n>=CAP || !(slash=wcsrchr(root,L'\\')))
        return fail(L"Cannot locate the application folder.",GetLastError());
    *slash=L'\0';
    if(FAILED(StringCchPrintfW(python,CAP,L"%s\\runtime\\pythonw.exe",root)) ||
       FAILED(StringCchPrintfW(boot,CAP,L"%s\\app\\start_preview.pyw",root)) ||
       FAILED(StringCchPrintfW(line,CAP,L"\"%s\" -I -B \"%s\"",python,boot)))
        return fail(L"The installation path is too long.",ERROR_FILENAME_EXCED_RANGE);
    STARTUPINFOW si={0}; PROCESS_INFORMATION pi={0};
    si.cb=sizeof(si);
    if(!CreateProcessW(python,line,NULL,NULL,FALSE,0,NULL,root,&si,&pi))
        return fail(L"Cannot start the bundled Python runtime. Extract the complete archive before running the application.",GetLastError());
    CloseHandle(pi.hThread);
    DWORD code=1;
    if(WaitForSingleObject(pi.hProcess,INFINITE)==WAIT_OBJECT_0)
        GetExitCodeProcess(pi.hProcess,&code);
    CloseHandle(pi.hProcess);
    return (int)code;
}
