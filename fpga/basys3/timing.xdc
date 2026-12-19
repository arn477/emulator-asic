# Timing. The 60 MHz chip clock is derived from the MMCM automatically.
create_clock -name sys_clk -period 10.000 [get_ports clk]

# All pins are asynchronous to the PC and to the attached devices: inputs go through two-flop synchronisers.
set_false_path -from [get_ports {btnC RsRx JA[*] JC[*]}]
set_false_path -to [get_ports {RsTx JA[*] JB[*] led[*] an[*]}]

