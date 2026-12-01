// 字段定义：i=列名(与 snapshot 中 v 的 key 一致)  n=显示名  c=分类  u=单位
// u: pct=百分数  yi_yuan=元→亿  yi_wan=万元→亿  yi_gu=万股→亿股  wan_shou=股→万手  bool=信号  num=原值
window.FIELDS=[
  // ================= 行情 =================
  {i:"close",         n:"现价",        c:"行情", u:"num"},
  {i:"open",          n:"开盘",        c:"行情", u:"num"},
  {i:"high",          n:"最高",        c:"行情", u:"num"},
  {i:"low",           n:"最低",        c:"行情", u:"num"},
  {i:"pre_close",     n:"昨收",        c:"行情", u:"num"},
  {i:"change",        n:"涨跌额",      c:"行情", u:"num"},
  {i:"pct_chg",       n:"涨幅",        c:"行情", u:"pct"},
  {i:"amplitude",     n:"振幅",        c:"行情", u:"pct"},

  // ================= 交易状态 =================
  {i:"is_limit_up",   n:"涨停",        c:"状态", u:"bool"},
  {i:"is_limit_down", n:"跌停",        c:"状态", u:"bool"},
  {i:"is_ex_dividend",n:"除权除息",    c:"状态", u:"bool"},
  {i:"close_gt_open", n:"收阳(C>O)",   c:"状态", u:"bool", s:1},

  // ================= 量能 =================
  {i:"volume",        n:"成交量",      c:"量能", u:"wan_shou"},
  {i:"amount",        n:"成交额",      c:"量能", u:"yi_yuan"},
  {i:"volume_ratio",  n:"量比",        c:"量能", u:"num"},
  {i:"vol_ratio_5",   n:"5日量比",     c:"量能", u:"num"},
  {i:"amt_ratio_20",  n:"20日额比",    c:"量能", u:"num"},
  {i:"OBV",           n:"OBV",         c:"量能", u:"num"},
  {i:"OBV_MA30",      n:"OBV均线30",   c:"量能", u:"num"},
  {i:"OBV_Slope10",   n:"OBV斜率10",   c:"量能", u:"num"},

  // ================= 估值 =================
  {i:"pe",            n:"市盈率",      c:"估值", u:"num"},
  {i:"pe_ttm",        n:"市盈率TTM",   c:"估值", u:"num"},
  {i:"pb",            n:"市净率",      c:"估值", u:"num"},
  {i:"ps",            n:"市销率",      c:"估值", u:"num"},
  {i:"ps_ttm",        n:"市销率TTM",   c:"估值", u:"num"},
  {i:"dv_ratio",      n:"股息率",      c:"估值", u:"pct"},
  {i:"dv_ttm",        n:"股息率TTM",   c:"估值", u:"pct"},

  // ================= 市值与股本 =================
  {i:"total_mv",      n:"总市值",      c:"市值", u:"yi_wan"},
  {i:"circ_mv",       n:"流通市值",    c:"市值", u:"yi_wan"},
  {i:"total_share",   n:"总股本",      c:"市值", u:"yi_gu"},
  {i:"float_share",   n:"流通股本",    c:"市值", u:"yi_gu"},
  {i:"free_share",    n:"自由流通股本", c:"市值", u:"yi_gu"},
  {i:"turnover_rate", n:"换手率",      c:"市值", u:"pct"},
  {i:"turnover_rate_f",n:"自由流通换手",c:"市值", u:"pct"},

  // ================= MACD =================
  {i:"MACD",          n:"MACD柱",      c:"MACD", u:"num"},
  {i:"DIF",           n:"DIF",         c:"MACD", u:"num"},
  {i:"DEA",           n:"DEA",         c:"MACD", u:"num"},
  {i:"MACD_W",        n:"MACD柱(周)",  c:"MACD", u:"num"},
  {i:"DIF_W",         n:"DIF(周)",     c:"MACD", u:"num"},
  {i:"DEA_W",         n:"DEA(周)",     c:"MACD", u:"num"},

  // ================= KDJ =================
  {i:"K",             n:"KDJ-K",       c:"KDJ", u:"num"},
  {i:"D",             n:"KDJ-D",       c:"KDJ", u:"num"},
  {i:"J",             n:"KDJ-J",       c:"KDJ", u:"num"},

  // ================= 均线 =================
  {i:"MA5",           n:"MA5",         c:"均线", u:"num"},
  {i:"MA10",          n:"MA10",        c:"均线", u:"num"},
  {i:"MA20",          n:"MA20",        c:"均线", u:"num"},
  {i:"MA30",          n:"MA30",        c:"均线", u:"num"},
  {i:"MA60",          n:"MA60",        c:"均线", u:"num"},
  {i:"MA100",         n:"MA100",       c:"均线", u:"num"},
  {i:"MA120",         n:"MA120",       c:"均线", u:"num"},
  {i:"MA200",         n:"MA200",       c:"均线", u:"num"},
  {i:"MA30_Slope",    n:"MA30斜率",    c:"均线", u:"num"},
  {i:"dev_ma10",      n:"距MA10偏离%",  c:"均线", u:"pct"},
  {i:"dev_ma20",      n:"距MA20偏离%",  c:"均线", u:"pct"},
  {i:"dev_ma60",      n:"距MA60偏离%",  c:"均线", u:"pct"},

  // ================= RSI 与波动 =================
  {i:"RSI6",          n:"RSI6",        c:"强弱", u:"num"},
  {i:"RSI12",         n:"RSI12",       c:"强弱", u:"num"},
  {i:"RSI14",         n:"RSI14",       c:"强弱", u:"num"},
  {i:"RSI24",         n:"RSI24",       c:"强弱", u:"num"},
  {i:"ATR14",         n:"ATR14",       c:"强弱", u:"num"},
  {i:"ATR14_Pct",     n:"ATR14占比",   c:"强弱", u:"pct"},
  {i:"CCI14",         n:"CCI14",       c:"强弱", u:"num"},
  {i:"ROC10",         n:"ROC10",       c:"强弱", u:"pct"},

  // ================= 布林 =================
  {i:"BOLL_UB",       n:"布林上轨",    c:"布林", u:"num"},
  {i:"BOLL_MB",       n:"布林中轨",    c:"布林", u:"num"},
  {i:"BOLL_LB",       n:"布林下轨",    c:"布林", u:"num"},
  {i:"BB_Width",      n:"布林带宽",    c:"布林", u:"num"},

  // ================= 趋势强度 =================
  {i:"ADX14",         n:"ADX14",       c:"趋势", u:"num"},
  {i:"PLUS_DI14",     n:"+DI14",       c:"趋势", u:"num"},
  {i:"MINUS_DI14",    n:"-DI14",       c:"趋势", u:"num"},

  // ================= 阶段表现 =================
  {i:"chg5",          n:"5日涨幅",     c:"阶段", u:"pct"},
  {i:"chg10",         n:"10日涨幅",    c:"阶段", u:"pct"},
  {i:"chg20",         n:"20日涨幅",    c:"阶段", u:"pct"},
  {i:"chg60",         n:"60日涨幅",    c:"阶段", u:"pct"},
  {i:"pos20",         n:"20日位置%",   c:"阶段", u:"pct"},
  {i:"pos60",         n:"60日位置%",   c:"阶段", u:"pct"},
  {i:"up_days",       n:"连涨天数",    c:"阶段", u:"num"},
  {i:"down_days",     n:"连跌天数",    c:"阶段", u:"num"},

  // ================= 信号（时序计算，归入各自的指标组） =================
  {i:"sig_macd_gold",        n:"MACD金叉",     c:"MACD", u:"bool", s:1},
  {i:"sig_macd_dead",        n:"MACD死叉",     c:"MACD", u:"bool", s:1},
  {i:"sig_macd_gold_above0", n:"MACD水上金叉",  c:"MACD", u:"bool", s:1},
  {i:"sig_macd_gold_below0", n:"MACD水下金叉",  c:"MACD", u:"bool", s:1},
  {i:"sig_macd_above0",      n:"MACD多方区域",  c:"MACD", u:"bool", s:1},
  {i:"sig_macd_below0",      n:"MACD空方区域",  c:"MACD", u:"bool", s:1},
  {i:"sig_macd_bar_up",      n:"MACD红柱走强",  c:"MACD", u:"bool", s:1},

  {i:"sig_kdj_gold",         n:"KDJ金叉",      c:"KDJ", u:"bool", s:1},
  {i:"sig_kdj_dead",         n:"KDJ死叉",      c:"KDJ", u:"bool", s:1},
  {i:"sig_kdj_oversold",     n:"KDJ超卖",      c:"KDJ", u:"bool", s:1},
  {i:"sig_kdj_overbought",   n:"KDJ超买",      c:"KDJ", u:"bool", s:1},

  {i:"sig_ma_bull",          n:"均线多头排列",  c:"均线", u:"bool", s:1},
  {i:"sig_ma_bear",          n:"均线空头排列",  c:"均线", u:"bool", s:1},
  {i:"sig_cross_ma5",        n:"上穿5日线",    c:"均线", u:"bool", s:1},
  {i:"sig_cross_ma10",       n:"上穿10日线",   c:"均线", u:"bool", s:1},
  {i:"sig_cross_ma20",       n:"上穿20日线",   c:"均线", u:"bool", s:1},
  {i:"sig_cross_ma60",       n:"上穿60日线",   c:"均线", u:"bool", s:1},
  {i:"sig_break_ma5",        n:"下破5日线",    c:"均线", u:"bool", s:1},
  {i:"sig_break_ma10",       n:"下破10日线",   c:"均线", u:"bool", s:1},
  {i:"sig_break_ma20",       n:"下破20日线",   c:"均线", u:"bool", s:1},
  {i:"sig_break_ma60",       n:"下破60日线",   c:"均线", u:"bool", s:1},

  {i:"sig_high20",           n:"20日新高",     c:"阶段", u:"bool", s:1},
  {i:"sig_high60",           n:"60日新高",     c:"阶段", u:"bool", s:1},
  {i:"sig_low20",            n:"20日新低",     c:"阶段", u:"bool", s:1},
  {i:"sig_low60",            n:"60日新低",     c:"阶段", u:"bool", s:1},

  {i:"sig_vol_surge",        n:"放量",         c:"量能", u:"bool", s:1},
  {i:"sig_vol_shrink",       n:"缩量",         c:"量能", u:"bool", s:1},
  {i:"sig_rsi_oversold",     n:"RSI超卖",      c:"强弱", u:"bool", s:1},
  {i:"sig_rsi_overbought",   n:"RSI超买",      c:"强弱", u:"bool", s:1},
  {i:"sig_boll_up",          n:"上破布林上轨",  c:"布林", u:"bool", s:1},
  {i:"sig_boll_down",        n:"跌破布林下轨",  c:"布林", u:"bool", s:1},

  // ================= 功能面（同花顺原公式本地求值，只用 OHLC） =================
  {i:"bb_bull",       n:"牛熊线·牛",       c:"功能面", u:"bool", s:1},
  {i:"bb_gap",        n:"牛熊线·快慢差%",  c:"功能面", u:"pct"},
  {i:"gs_zone",       n:"GS策略·G区",      c:"功能面", u:"bool", s:1},
  {i:"gs_gap",        n:"GS策略·乖离%",    c:"功能面", u:"pct"},
  {i:"radar_bull",    n:"主力雷达·多头",   c:"功能面", u:"bool", s:1},
  {i:"radar_gap",     n:"雷达·主散差",     c:"功能面", u:"num"},
  {i:"trend_pos_ok",  n:"趋势雷达·未超买", c:"功能面", u:"bool", s:1},
  {i:"trend_pos",     n:"趋势雷达·平均线", c:"功能面", u:"num"},
  {i:"org_active",    n:"机构活跃度·活跃", c:"功能面", u:"bool", s:1},
  {i:"org_mx",        n:"机构活跃度·MX",   c:"功能面", u:"num"},
  {i:"mx_prev",       n:"MX·昨日",        c:"功能面", u:"num"},
  {i:"mx_peak10",     n:"MX·近10日最高",   c:"功能面", u:"num"},
  {i:"five_score",    n:"五指标共振数",    c:"功能面", u:"num"}
];
