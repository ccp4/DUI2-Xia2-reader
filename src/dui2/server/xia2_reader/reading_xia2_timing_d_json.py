import sys, os, json

try:
    from graph_common import (
    reversed_find_str, is_output_key, has_file_extension,
    find_implicit_parent, find_param_parent, print_graph_table,
    export_reusable_graph_list, is_dials_command, find_work_dirs,
    build_reusable_graph_list, run_predicts_n_reports, to_dui2_tree,
    run_n_spit_out, is_report_command, new_report_entry, find_html_reports,
    POSITIONAL_IN, POSITIONAL_OUT,
)

except ModuleNotFoundError:
    from dui2.server.xia2_reader.graph_common import (
    reversed_find_str, is_output_key, has_file_extension,
    find_implicit_parent, find_param_parent, print_graph_table,
    export_reusable_graph_list, is_dials_command, find_work_dirs,
    build_reusable_graph_list, run_predicts_n_reports, to_dui2_tree,
    run_n_spit_out, is_report_command, new_report_entry, find_html_reports,
    POSITIONAL_IN, POSITIONAL_OUT,
)


# commands without arguments that work on what the previous command wrote,
# e.g.: convert-mtz-sca converts the .mtz just written by dials.export/merge
USES_PREVIOUS_OUTPUT = ["convert-mtz-sca"]


def split_cmd_line(cmd_str):
    # every command in timing_data.json looks like:  prog  'arg1' 'arg2' ...
    cmd_str = cmd_str.strip()
    divide_pos = cmd_str.find("'")
    if divide_pos == -1:
        # command without arguments, e.g.: xia2.report
        return cmd_str, []

    exe_cmd = cmd_str[0:divide_pos].strip()
    par_lst = []
    for inner_cmd in cmd_str[divide_pos + 1:-1].split("' '"):
        if inner_cmd != "":
            par_lst.append(inner_cmd)

    return exe_cmd, par_lst


def classify_params(par_lst):
    # returns file names (no path) of possible inputs and of written outputs,
    # plus the remaining parameters (as given) in tuning_params_lst
    from_prev_lst = []
    for_next_lst = []
    tuning_params_lst = []
    skip_next = False
    for pos, single_par in enumerate(par_lst):
        if skip_next:
            skip_next = False

        elif (
            single_par in POSITIONAL_IN + POSITIONAL_OUT
            and pos + 1 < len(par_lst)
        ):
            file_name = reversed_find_str(str_in = par_lst[pos + 1])
            if single_par in POSITIONAL_OUT:
                for_next_lst.append(file_name)

            else:
                from_prev_lst.append(file_name)

            skip_next = True

        elif "=" in single_par:
            key = single_par[0:single_par.find("=")]
            value = single_par[single_par.find("=") + 1:]
            if value == "" or " " in value:
                # not a file, e.g.: dispersion.kernel_size=3 3
                tuning_params_lst.append(single_par)
                continue

            file_name = reversed_find_str(str_in = value, lst_sep_lst = [os.sep])
            if is_output_key(key) and "." in file_name:
                for_next_lst.append(file_name)

            elif not is_output_key(key) and (
                "input" in key or has_file_extension(file_name)
            ):
                from_prev_lst.append(file_name)

            else:
                # values, and non file outputs like output.project_name=...
                tuning_params_lst.append(single_par)

        elif has_file_extension(reversed_find_str(str_in = single_par)):
            from_prev_lst.append(reversed_find_str(str_in = single_par))

        else:
            tuning_params_lst.append(single_par)

    return from_prev_lst, for_next_lst, tuning_params_lst


def find_expt_n_refl(file_lst):

    # picks the .expt and the .refl files, needed by export_reusable_graph_list
    expt_lst = []
    refl_lst = []
    for file_name in file_lst:
        if file_name.endswith(".expt"):
            expt_lst.append(file_name)

        elif file_name.endswith(".refl"):
            refl_lst.append(file_name)

    return expt_lst, refl_lst


def add_connection(parent_dict, child_dict, file_name):
    parent_poss = parent_dict["curr_poss"]
    if parent_poss not in child_dict["parent_pos_lst"]:
        child_dict["parent_pos_lst"].append(parent_poss)
        child_dict["files_from_parent_dict"][parent_poss] = []
        parent_dict["chidren_pos_lst"].append(child_dict["curr_poss"])

    if file_name not in child_dict["files_from_parent_dict"][parent_poss]:
        child_dict["files_from_parent_dict"][parent_poss].append(file_name)


# xia2 (lib/bits.auto_logfiler) names the log of every step:
#   <work_dir>/<run number>_<program>.log  or  ..._<program>_<TAG>.log
# e.g.: 5_dials.index.log, 13_dials.integrate_INTEGRATE.log,
# the same run number starts the names of the files that step writes,
# e.g.: output.experiments=5_indexed.expt


def run_number_of(file_name):
    # 5_indexed.expt -> 5,  AUTOMATIC_DEFAULT_scaled.mtz -> None
    num_str = file_name.split("_")[0]
    if num_str.isdecimal() and num_str != file_name:
        return int(num_str)

    return None


def hinted_run_number(cmd_dict):
    # run number written in the names of the files this step wrote
    for file_name in cmd_dict["for_next_lst"]:
        run_number = run_number_of(file_name)
        if run_number is not None:
            return run_number

    return None


def logs_in_dir(work_dir, exe_cmd):
    # {run number: full path} of every xia2 log of exe_cmd in work_dir
    found_dict = {}
    if work_dir is None or not os.path.isdir(work_dir):
        return found_dict

    for file_name in os.listdir(work_dir):
        if not file_name.endswith(".log"):
            continue

        run_number = run_number_of(file_name)
        if run_number is None:
            continue

        rest = file_name[len(str(run_number)) + 1:-len(".log")]
        if rest == exe_cmd or rest.startswith(exe_cmd + "_"):
            found_dict[run_number] = os.path.join(work_dir, file_name)

    return found_dict


def find_log_files(list_of_commands):
    # sets cmd_dict['log_file_path'], None when no log is found
    #
    # 1) the run number of the step, from its output file names
    # 2) a step without numbered outputs (e.g.: dials.merge) takes the
    #    smallest run number of its program in work_dir that is bigger than
    #    the number of the previous step and smaller than the next hinted one,
    #    xia2 gives run numbers in order and the steps run one after another
    hint_lst = []
    for cmd_dict in list_of_commands:
        hint_lst.append(hinted_run_number(cmd_dict))

    last_number = 0
    for pos, cmd_dict in enumerate(list_of_commands):
        cmd_dict["log_file_path"] = None
        found_dict = logs_in_dir(cmd_dict["work_dir"], cmd_dict["exe_cmd"])
        run_number = hint_lst[pos]
        if run_number is None or run_number not in found_dict:
            next_hint = None
            for later_hint in hint_lst[pos + 1:]:
                if later_hint is not None:
                    next_hint = later_hint
                    break

            run_number = None
            for candidate in sorted(found_dict):
                if candidate > last_number and (
                    next_hint is None or candidate < next_hint
                ):
                    run_number = candidate
                    break

        if run_number is None:
            print(
                "Log file not found for:",
                cmd_dict["curr_poss"], cmd_dict["exe_cmd"]
            )

        else:
            cmd_dict["log_file_path"] = found_dict[run_number]
            last_number = run_number


def get_list_of_commands(path_in, bigger_lin_in = 0):
    #print("file 2 read = ", path_in)
    curr_poss = bigger_lin_in
    #print("curr_poss(get_list_of_commands)=", curr_poss)

    json_file = open(path_in, "r", encoding="utf-8")
    entries_lst = json.load(json_file)
    json_file.close()

    list_of_commands = []
    # dials.report runs, their HTML goes to the step whose output they read
    report_lst = []
    for entry in entries_lst:
        exe_cmd, par_lst = split_cmd_line(entry["command"])
        if is_report_command(exe_cmd):
            report_lst.append(
                new_report_entry(exe_cmd, par_lst, len(list_of_commands))
            )
            continue

        if not is_dials_command(exe_cmd):
            continue

        (
            from_prev_lst, for_next_lst, tuning_params_lst
        ) = classify_params(par_lst)
        expt_from_prev_lst, refl_from_prev_lst = find_expt_n_refl(from_prev_lst)
        expt_for_next_lst, refl_for_next_lst = find_expt_n_refl(for_next_lst)
        cmd_dict = {
            "exe_cmd"                   :exe_cmd,
            "par_lst"                   :par_lst,
            "tuning_params_lst"         :tuning_params_lst,
            "from_prev_lst"             :from_prev_lst,
            "for_next_lst"              :for_next_lst,
            "expt_from_prev_lst"        :expt_from_prev_lst,
            "refl_from_prev_lst"        :refl_from_prev_lst,
            "expt_for_next_lst"         :expt_for_next_lst,
            "refl_for_next_lst"         :refl_for_next_lst,
            "parent_pos_lst"            :[],
            "chidren_pos_lst"           :[],
            "files_from_parent_dict"    :{},
            "external_files_lst"        :[],
            "time_start"                :entry.get("time_start"),
            "time_end"                  :entry.get("time_end"),
            "curr_poss"                 :curr_poss,
        }
        curr_poss += 1
        list_of_commands.append(cmd_dict)

    find_work_dirs(list_of_commands)
    find_log_files(list_of_commands)
    find_html_reports(list_of_commands, report_lst)

    # node number (curr_poss) -> command dict, numbers start at bigger_lin_in
    cmd_by_poss = {}
    for cmd_dict in list_of_commands:
        cmd_by_poss[cmd_dict["curr_poss"]] = cmd_dict
    # file name -> position of the most recent command that wrote it

    producer_of = {}
    for cur_num, curr_dict in enumerate(list_of_commands):
        for file_name in curr_dict["from_prev_lst"]:
            if file_name in producer_of:
                parent_poss = producer_of[file_name]

            else:
                parent_poss = find_implicit_parent(
                    file_name, list_of_commands[0:cur_num]
                )

            if parent_poss is not None:
                add_connection(
                    cmd_by_poss[parent_poss], curr_dict, file_name
                )

            elif has_file_extension(file_name):
                curr_dict["external_files_lst"].append(file_name)

        for single_par in curr_dict["tuning_params_lst"]:
            parent_poss = find_param_parent(
                single_par, list_of_commands[0:cur_num]
            )
            if parent_poss is not None:
                add_connection(
                    cmd_by_poss[parent_poss], curr_dict, single_par
                )

        if curr_dict["exe_cmd"] in USES_PREVIOUS_OUTPUT and cur_num > 0:
            add_connection(
                list_of_commands[cur_num - 1], curr_dict, "(implicit)"
            )

        for file_name in curr_dict["for_next_lst"]:
            producer_of[file_name] = curr_dict["curr_poss"]


    #print("\n producer_of =", producer_of)

    to_dui2_tree(list_of_commands, root_poss = bigger_lin_in - 1)
    return list_of_commands, curr_poss


def run_n_get_tree(
    path_to_xia2_run_dir = None, bigger_lin_from_dui2 = None, req_obj = None,
    xia2_pars = None
):
    # xia2_pars: extra parameters, e.g.: ["reverse_phi=True"]
    if xia2_pars is None:
        xia2_pars = []

    dir_2_change = os.getcwd()
    run_n_spit_out(
        [
            "xia2", "--integrate", "--timing", path_to_xia2_run_dir
        ] + list(xia2_pars), dir_2_change, req_obj
    )

    ended_str = os.sep + "xia2-timing.json"
    path_to_timing_file = dir_2_change + ended_str

    to_edit = '''
    if path_to_xia2_run_dir.endswith(ended_str):
        print("using path: '", path_to_xia2_run_dir, "' as given by user")
        path_to_timing_file = path_to_xia2_run_dir

    else:
        print("adding: '", ended_str, "' to given path")
        path_to_timing_file = path_to_xia2_run_dir + ended_str
    '''

    lst_cmd, bigger_lin_out = get_list_of_commands(
        path_in = path_to_timing_file,
        bigger_lin_in = bigger_lin_from_dui2 + 1
    )

    ############################################################## same 1
    """dict_w_lst_cmd = build_reusable_graph_list(
        list_of_commands = lst_cmd, bigger_lin_in = bigger_lin_out,
        import_lin = bigger_lin_from_dui2
    )"""
    ############################################################## same 2
    dict_w_lst_cmd = build_reusable_graph_list(lst_cmd)



    dict_w_lst_cmd = run_predicts_n_reports(
        all_dat = dict_w_lst_cmd, arg_in = ended_str, req_obj = req_obj
    )
    return dict_w_lst_cmd


def main():
    try:
        arg_in = sys.argv[1]

    except IndexError:
        print("\n Enter path of file to read /FULL/PATH/TO/xia2-debug.txt \n")
        all_dat = {}

    else:
        lst_cmd, bigger_lin_out = get_list_of_commands(
            path_in = arg_in, bigger_lin_in = 0
        )
        all_dat = build_reusable_graph_list(lst_cmd)
        all_dat = run_predicts_n_reports(all_dat, arg_in, req_obj = None)
        print_graph_table(list_of_commands = lst_cmd)

    export_reusable_graph_list(all_dat)


if __name__ == "__main__":
    main()
