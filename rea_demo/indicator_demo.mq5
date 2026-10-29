// REA test fixture only. Not a production trading EA.
int rsiHandle = INVALID_HANDLE;
int emaHandle = INVALID_HANDLE;

double rsiBuffer[];
double emaBuffer[];

void OnInit()
{
    rsiHandle = iRSI(_Symbol, PERIOD_M5, 14, PRICE_CLOSE);
    emaHandle = iMA(_Symbol, PERIOD_M5, 20, 0, MODE_EMA, PRICE_CLOSE);
}

void OnTick()
{
    int rsiCopied = CopyBuffer(rsiHandle, 0, 0, 1, rsiBuffer);
    int emaCopied = CopyBuffer(emaHandle, 0, 0, 1, emaBuffer);

    if (rsiCopied > 0 && emaCopied > 0 &&
        rsiBuffer[0] > 50 && Close[0] > emaBuffer[0])
    {
        Print("Possible BUY signal");
    }

    if (rsiCopied > 0 && emaCopied > 0 &&
        rsiBuffer[0] < 30 && Close[0] < emaBuffer[0])
    {
        Print("Possible SELL signal");
    }
}
