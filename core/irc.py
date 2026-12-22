import asyncio
import re
import ssl
import threading
import core.constants as const
from typing import TYPE_CHECKING, Optional, Self
from core import utils
from core.classes.modules import rehash
from core.classes.interfaces.iprotocol import IProtocol
from core.utils import tr

if TYPE_CHECKING:
    from core.loader import Loader

class Irc:
    _instance: Self | None = None
    _initialized: bool = False

    def __new__(cls, *args, **kwargs):

        if cls._instance is None:
            cls._instance = super().__new__(cls)

        return cls._instance

    def __init__(self, loader: 'Loader'):

        if self._initialized:
            loader.Logs.warning('Trying to call a second time Irc')
            return

        self._initialized = True
        self.signal: bool = True

        # Load Context class (Loader)
        self.ctx = loader

        # Define Reader and Writer
        self.reader: Optional[asyncio.StreamReader] = None
        self.writer: Optional[asyncio.StreamWriter] = None
        self.Protocol: 'IProtocol'

        # Lancer toutes les 30 secondes des actions de nettoyages
        self.beat = self.ctx.Config.DEFENDER_HEARTBEAT_FREQUENCY

        # ID du serveur qui accueil le service ( Host Serveur Id )
        self.HSID = self.ctx.Config.HSID

        # Charset utiliser pour décoder/encoder les messages
        self.CHARSET = self.ctx.Config.SERVEUR_CHARSET
        """0: utf-8 | 1: iso-8859-1"""

        # define first reputation score to 0
        self.first_score: int = 0

        # Define first IP connexion
        self.first_connexion_ip: Optional[str] = None

        # Load Commands Utils
        # self.Commands = self.Loader.Commands
        """Command utils"""
        self.ctx.Commands.build_command(0, 'core', 'help', 'This provide the help')
        self.ctx.Commands.build_command(0, 'core', 'auth', 'Login to the IRC Service')
        self.ctx.Commands.build_command(0, 'core', 'copyright', 'Give some information about the IRC Service')
        self.ctx.Commands.build_command(0, 'core', 'uptime', 'Give you since when the service is connected')
        self.ctx.Commands.build_command(0, 'core', 'firstauth', 'First authentication of the Service')
        self.ctx.Commands.build_command(1, 'core', 'deauth', 'Deauth from the irc service')
        self.ctx.Commands.build_command(1, 'core', 'checkversion', 'Check the version of the irc service')
        self.ctx.Commands.build_command(2, 'core', 'show_modules', 'Display a list of loaded modules')
        self.ctx.Commands.build_command(2, 'core', 'show_channels', 'Display a list of active channels')
        self.ctx.Commands.build_command(2, 'core', 'show_users', 'Display a list of connected users')
        self.ctx.Commands.build_command(2, 'core', 'show_admins', 'Display a list of administrators')
        self.ctx.Commands.build_command(2, 'core', 'show_configuration', 'Display the current configuration settings')
        self.ctx.Commands.build_command(2, 'core', 'show_cache', 'Display the current cache')
        self.ctx.Commands.build_command(2, 'core', 'clear_cache', 'Clear the cache!')
        self.ctx.Commands.build_command(3, 'core', 'addaccess', 'Add a user or entity to an access list with specific permissions.')
        self.ctx.Commands.build_command(3, 'core', 'editaccess', 'Modify permissions for an existing user or entity in the access list.')
        self.ctx.Commands.build_command(3, 'core', 'delaccess', 'Remove a user or entity from the access list.')
        self.ctx.Commands.build_command(3, 'core', 'cert', 'Append your new fingerprint to your account!')
        self.ctx.Commands.build_command(4, 'core', 'quit', 'Disconnect the bot or user from the server.')
        self.ctx.Commands.build_command(4, 'core', 'rehash', 'Reload the configuration file without restarting')
        self.ctx.Commands.build_command(4, 'core', 'restart', 'Restart the bot or service.')
        self.ctx.Commands.build_command(4, 'core', 'raw', 'Send a raw command directly to the IRC server')
        self.ctx.Commands.build_command(4, 'core', 'print_vars', 'Print users in a file.')
        self.ctx.Commands.build_command(4, 'core', 'show_timers', 'Display active timers')
        self.ctx.Commands.build_command(4, 'core', 'show_threads', 'Display active threads in the system')
        self.ctx.Commands.build_command(4, 'core', 'show_asyncio', 'Display active asyncio')
        self.ctx.Commands.build_command(4, 'core', 'start_rpc', 'Start defender jsonrpc server')
        self.ctx.Commands.build_command(4, 'core', 'stop_rpc', 'Stop defender jsonrpc server')
        self.ctx.Commands.build_command(4, 'core', 'load', 'Load an existing module')
        self.ctx.Commands.build_command(4, 'core', 'unload', 'Unload a module')
        self.ctx.Commands.build_command(4, 'core', 'reload', 'Reload a module')

    ##############################################
    #               CONNEXION IRC                #
    ##############################################

    async def run(self):
        try:
            self.signal = True

            await self.ctx.Trust.sync_from_db()

            await self.connect()
            await self.listen()
        except asyncio.exceptions.IncompleteReadError as ie:
            # When IRCd server is down
            # asyncio.exceptions.IncompleteReadError: 0 bytes read on a total of undefined expected bytes
            self.ctx.Logs.critical("IRCd server is no more connected! %s", ie)
        except asyncio.exceptions.CancelledError as cerr:
            self.ctx.Logs.debug("Asyncio CancelledError reached! %s", cerr)
        except KeyboardInterrupt as ke:
            self.ctx.Logs.debug("Interruption by key: %s", ke)
        except OSError as err:
            self.ctx.Logs.critical('Connection Failed: %s', err)
            self.signal = False
        finally:
            self.ctx.Logs.debug("Finally we destroy it")
            await self.ctx.Base.on_serv_shutdown()

    async def connect(self):

        try:
            if self.ctx.Config.SERVEUR_SSL:
                self.reader, self.writer = await asyncio.open_connection(self.ctx.Config.SERVEUR_IP,
                                                                         self.ctx.Config.SERVEUR_PORT,
                                                                         ssl=self.ctx.Utils.get_ssl_context())
                
                ssl_obj = self.writer.get_extra_info('ssl_object')
                if ssl_obj:
                    self.ctx.Config.SSL_VERSION = ssl_obj.version()
            else:
                self.reader, self.writer = await asyncio.open_connection(self.ctx.Config.SERVEUR_IP,
                                                                         self.ctx.Config.SERVEUR_PORT)

            # Check if New version available
            self.ctx.Base.set_current_defender_version()
            self.ctx.Base.get_latest_version()
            self.ctx.User.init_defender_user()

            self.Protocol = self.ctx.PFactory.get()
            self.Protocol.register_command()
            await self.Protocol.send_link()

        except OSError:
            self.signal = False
            raise

    async def listen(self):

        query = f"SELECT count(id) as c FROM {self.ctx.Config.TABLE_ADMIN}"
        result = await self.ctx.Base.db_execute_query(query)
        result_db = result.fetchone()

        if result_db is not None and result_db[0] > 0:
            self.ctx.Commands.drop_command('firstauth', 'core')

        self.ctx.DThreading.create_thread(self.ctx.Utils.heartbeat, self.ctx, self.beat, run_once=True)
        self.ctx.DAsyncio.create_task(self.ctx.Utils.run_garbage_collector,
                                      self.ctx,
                                      task_name='Defender Collect Garbarge',
                                      run_once=True,
                                      task_flag=True)

        while self.signal:
            if self.reader:
                data = await self.reader.readuntil(self.Protocol.end_of_line)
                await self.send_response(data.splitlines())

    async def send_response(self, responses:list[bytes]) -> None:
        try:
            for data in responses:
                response = data.decode(self.CHARSET[0]).split()
                await self.cmd(response)

        except (UnicodeEncodeError, UnicodeDecodeError) as ue:
            for data in responses:
                response = data.decode(self.CHARSET[1], 'replace').split()
                await self.cmd(response)
            self.ctx.Logs.error(f'UnicodeEncodeError: {ue}')
            self.ctx.Logs.error(responses)
        except AssertionError as ae:
            self.ctx.Logs.error(f"Assertion error : {ae}")

    # --------------------------------------------
    #            END OF IRC CONNECTION           #
    # --------------------------------------------

    async def join_saved_channels(self) -> None:
        """## Joining saved channels"""
        exec_query = await self.ctx.Base.db_execute_query(f'SELECT distinct channel_name FROM {self.ctx.Config.TABLE_CHANNEL}')
        result_query = exec_query.fetchall()

        if self.Protocol:
            if result_query:
                for chan_name in result_query:
                    chan = chan_name[0]
                    await self.Protocol.send_sjoin(channel=chan)
        else:
            self.ctx.Logs.error('Error Protocol: The protocol is not set!')

        return None

    async def generate_help_menu(self, nickname: str, module: Optional[str] = None) -> None:

        # Check if the nickname is an admin
        proto = self.Protocol
        co = const.Colors
        admin_obj = self.ctx.Admin.get_admin(nickname)
        dnickname = self.ctx.Config.SERVICE_NICKNAME
        current_level = 0

        if module:
            _module = self.ctx.ModuleUtils.model_get_module(module or '')
            if _module is None:
                await proto.send_notice(
                    nick_from=dnickname,
                    nick_to=nickname,
                    msg=f" This module {module} does not exist!"
                )
                return None

        if admin_obj is not None:
            current_level = admin_obj.level
        
        _commands = self.ctx.Commands.get_commands_by_level(current_level)

        await proto.send_notice(nick_from=dnickname,nick_to=nickname, msg=f" ***************** LISTE DES COMMANDES *****************")
        header = f"  {'Level':<8}| {'Command':<25}| {'Module':<15}| {'Description':<35}"
        line = "-"*75
        await proto.send_notice(nick_from=dnickname,nick_to=nickname, msg=header)
        await proto.send_notice(nick_from=dnickname,nick_to=nickname, msg=f"  {line}")
        for cmd in _commands:
            if module is None or cmd.module_name.lower() == module.lower():
                await proto.send_notice(
                        nick_from=dnickname, 
                        nick_to=nickname, 
                        msg=f"  {co.black}{cmd.command_level:<8}{co.nogc}| {cmd.command_name:<25}| {cmd.module_name:<15}| {cmd.description:<35}"
                        )

        return None

    async def thread_check_for_new_version(self, fromuser: str) -> None:

        _app_current_version = self.ctx.Config.CURRENT_VERSION
        _app_latest_version = self.ctx.Config.LATEST_VERSION
        _dnickname = self.ctx.Config.SERVICE_NICKNAME
        _proto = self.Protocol

        await self.ctx.DAsyncio.create_safe_task(
            self.ctx.DAsyncio.create_io_thread(
                self.ctx.Base.get_latest_version, run_once=True
            )
        ).task

        _newversion = self.ctx.Base.check_for_new_version()

        if _newversion:
            await _proto.send_notice(nick_from=_dnickname, nick_to=fromuser, msg=f" New Version available : {_app_current_version} >>> {_app_latest_version}")
            await _proto.send_notice(nick_from=_dnickname, nick_to=fromuser, msg=" Please run (git pull origin main) in the current folder")
        else:
            await _proto.send_notice(nick_from=_dnickname, nick_to=fromuser, msg=" You have the latest version of defender")

        return None

    async def cmd(self, data: list[str]) -> None:
        """Parse server response

        Args:
            data (list[str]): Server response splitted in a list
        """
        _proto = self.Protocol
        _logs = self.ctx.Logs
        _utils = self.ctx.Utils
        try:
            original_response: list[str] = data.copy()
            if len(original_response) < 2:
                _logs.warning('Size (%s) - %s',str(len(original_response)), original_response)
                return None

            _logs.log(self.ctx.ServiceLogging.SRVMSG_LEVEL, '>> %s', _utils.hide_sensitive_data(original_response)),
            parsed_protocol = _proto.get_ircd_protocol_position(cmd=original_response)
            modules = self.ctx.ModuleUtils.model_get_loaded_modules().copy()

            for parsed in _proto.Handler.get_ircd_commands():
                if parsed.command_name.upper() == parsed_protocol:
                    await parsed.func(original_response)
                    for module in modules:
                        if hasattr(module, 'class_instance'):
                            if module.class_instance.is_loaded:
                                if _utils.is_coroutinefunction(module.class_instance.cmd):
                                    await module.class_instance.cmd(original_response)
                                else:
                                    self.ctx.Logs.critical('The Method of the module %s is not a coroutine',
                                                           module.class_instance.module_name)
                    break

            del (_logs, _utils, _proto,
                 parsed_protocol, modules,
                 original_response)

        except IndexError as ie:
            _logs.error('Index Error: %s', ie, exc_info=True)
        except Exception as err:
            _logs.error('General Error: %s', err, exc_info=True)

    async def hcmds(self, user: str, channel: Optional[str], cmd: list, fullcmd: Optional[list]) -> None:
        """Create

        Args:
            user (str): The user who sent the query
            channel (Union[str, None]): If the command contain the channel
            cmd (list): The defender cmd
            fullcmd (list, optional): The full list of the cmd coming from PRIVMS. Defaults to [].

        Returns:
            None: Nothing to return
        """
        u = self.ctx.User.get_user(user)
        """The User Object"""
        p = self.Protocol
        """The Protocol Object"""
        _logs = self.ctx.Logs
        """The Logging object"""

        if u is None:
            return None


        fromuser = u.nickname
        # set Current admin if any.
        self.ctx.Settings.current_admin = self.ctx.Admin.get_admin(user)
        colors = const.Colors

        # Defender information
        dnickname = self.ctx.Config.SERVICE_NICKNAME
        dchanlog = self.ctx.Config.SERVICE_CHANLOG

        if len(cmd) > 0:
            command = str(cmd[0]).lower()
        else:
            return None

        if not self.ctx.Commands.is_client_allowed_to_run_command(fromuser, command):
            command = 'notallowed'

        # Envoyer la commande aux classes dynamiquement chargées
        if command != 'notallowed':
            for module in self.ctx.ModuleUtils.DB_MODULES:
                await module.class_instance.hcmds(user, channel, cmd, fullcmd)

        match command:

            case 'notallowed':
                try:
                    current_command = str(cmd[0])
                    await self.Protocol.send_priv_msg(
                        msg=tr('[ %s%s%s ] - Access denied to %s',
                               colors.red, current_command.upper(), colors.nogc, fromuser),
                        nick_from=dnickname,
                        channel=dchanlog
                        )

                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=tr('Access denied!')
                        )

                except IndexError as ie:
                    _logs.error('Index Error: ', ie)

            case 'deauth':
                # Syntax. !deauth
                _deauth = self.ctx.Admin.deauth(client=u)
                if _deauth.error:
                    await p.send_priv_msg(
                        msg=tr("[ %s%s%s ] - Impossible to de-auth %s from %s",
                               colors.red, command.upper(), colors.nogc, u.nickname, dnickname),
                        nick_from=dnickname,
                        channel=dchanlog)
                    await p.send_notice(dnickname, u.nickname,
                                        tr("[ %s ] Impossible to deauth %s from %s",
                                           command.upper(), u.nickname, dnickname))
                else:
                    await p.send_priv_msg(
                        msg=tr("[ %s%s%s ] - %s has been disconnected from %s",
                               colors.red, command.upper(), colors.nogc, u.nickname, dnickname),
                        nick_from=dnickname,
                        channel=dchanlog
                    )

                    await p.send_notice(dnickname, u.nickname,
                                        tr("[ %s ] You have been successfully disconnected from %s",
                                           command.upper(), u.nickname))
                return None

            case 'firstauth':
                # Syntax. /msg defender firstauth OWNER_NICKNAME OWNER_PASSWORD
                # Check command
                current_nickname = fromuser
                current_command = str(cmd[0])

                if not current_nickname:
                    _logs.critical("This nickname [%s] don't exist", fromuser)
                    return None

                if len(cmd) < 3:
                    await self.Protocol.send_notice(dnickname, fromuser,
                                                    tr("Syntax. /msg %s %s [OWNER_NICKNAME] [OWNER_PASSWORD]",
                                                       dnickname, current_command))
                    return None

                query = f"SELECT count(id) as c FROM {self.ctx.Config.TABLE_ADMIN}"
                result = await self.ctx.Base.db_execute_query(query)
                result_db = result.fetchone()

                if result_db:
                    if result_db[0] > 0:
                        await self.Protocol.send_notice(
                            nick_from=dnickname,
                            nick_to=fromuser,
                            msg=tr("You can't use this command anymore ! Please use [%sauth] instead",
                                   self.ctx.Config.SERVICE_PREFIX)
                            )
                        return None

                # Credentials sent from the user
                cmd_owner = str(cmd[1])
                cmd_password = str(cmd[2])

                # Credentials coming from the Configuration
                config_owner    = self.ctx.Config.OWNER
                config_password = self.ctx.Config.PASSWORD

                if cmd_owner != config_owner:
                    _logs.critical('The nickname sent [%s] is different than the configuration owner [%s] !',
                                   cmd_owner, config_owner)
                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=tr("The nickname sent [%s] is different "
                               "than the one set in the configuration file !", cmd_owner)
                        )
                    return None

                if cmd_owner == config_owner and cmd_password == config_password:
                    await self.ctx.Base.db_create_first_admin()

                    if not self.ctx.Admin.insert_from_client(u, cmd_owner, 5, self.ctx.Settings.global_lang):
                        _logs.error('[AUTHENTICATION] Error while inserting an Admin from an existing client!')
                        await self.Protocol.send_priv_msg(
                                                msg=tr("[ %s %s %s ] - %s has an issue to logging! See defender logs.",
                                                       colors.red, current_command.upper(), colors.nogc, current_nickname),
                                                nick_from=dnickname,
                                                channel=dchanlog)
                        return None

                    await self.Protocol.send_priv_msg(
                        msg=tr("[%s %s %s] - %s is now connected to %s",
                               colors.green, current_command.upper(), colors.nogc, fromuser, dnickname),
                        nick_from=dnickname,
                        channel=dchanlog
                        )

                    await self.Protocol.send_notice(dnickname, fromuser,
                                                    tr("Successfuly connected to %s",
                                                       dnickname))
                else:
                    await self.Protocol.send_priv_msg(
                        msg=tr("[ %s %s %s ] - %s provided a wrong password!",
                               colors.red, current_command.upper(), colors.nogc, current_nickname),
                        nick_from=dnickname,
                        channel=dchanlog
                        )

                    await self.Protocol.send_notice(dnickname, fromuser, tr("Wrong password!"))

                return None

            case 'auth':
                # Syntax. !auth nickname password
                if len(cmd) < 3:
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"/msg {dnickname} {command.upper()} [nickname] [password]")
                    return None

                user_to_log = cmd[1]
                password = cmd[2]
                current_client = u
                admin_obj = self.ctx.Admin.get_admin(fromuser)

                if not current_client:
                    # This case should never happen
                    await self.Protocol.send_priv_msg(nick_from=dnickname, 
                                                msg=f"[ {colors.red}{str(command).upper()} FAIL{colors.nogc} ] - Nickname {fromuser} is trying to connect to defender wrongly",
                                                channel=dchanlog)
                    return None
                
                if admin_obj:
                    await self.Protocol.send_priv_msg(nick_from=dnickname, 
                                                msg=f"[ {colors.green}{str(command).upper()}{colors.nogc} ] - {fromuser} is already connected to {dnickname}",
                                                channel=dchanlog)
                    await self.Protocol.send_notice(dnickname, fromuser, tr("You are already connected to %s", dnickname))
                    return None

                if await self.ctx.Admin.db_auth_admin_legacy(current_client, user_to_log, password):
                    _admin = self.ctx.Admin.get_admin(current_client.uid)
                    if _admin:
                        account = _admin.account or ''

                        await self.Protocol.send_priv_msg(nick_from=dnickname,
                                                          msg=tr("[ %s%s SUCCESS%s ] - %s (%s) is now connected to %s",
                                                                 colors.green, str(command).upper(), colors.nogc,
                                                                 current_client.nickname, account, dnickname),
                                                          channel=dchanlog)
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                        msg=tr("Successfuly connected to %s",
                                                               dnickname))
                        _logs.info("User %s (%s) is now connected to %s",
                                   current_client.nickname, account, dnickname)
                    return None
                else:
                    await self.Protocol.send_priv_msg(nick_from=dnickname, 
                                                msg=tr('[ %s%s FAIL%s ] - %s provided a wrong password!',
                                                       colors.red, str(command).upper(), colors.nogc, current_client.nickname),
                                                channel=dchanlog)
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=tr("Wrong password!"))
                    _logs.info('Wrong password used by %s (%s) ! Authentication failed!',
                                       current_client.nickname, current_client.remote_ip)
                    return None

            case 'addaccess':
                try:
                    # .addaccess adator 5 password
                    if len(cmd) < 4:
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"Right command : /msg {dnickname} addaccess [nickname] [level] [password]")
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg="level: from 1 to 4")
                        return None

                    new_admin = str(cmd[1])
                    level = self.ctx.Base.convert_to_int(cmd[2])
                    password = str(cmd[3])

                    if level:
                        await self.ctx.Admin.db_create_new_admin(fromuser, new_admin, level, password)
                    else:
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                        msg="Level you provided is not numeric! (Level: from 1 to 4)")
                    return None

                except IndexError as ie:
                    _logs.error('Index Error: %s', ie)
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                    msg=f"/msg {dnickname} addaccess [nickname] [level] [password]")
                except TypeError as te:
                    _logs.error('Type Error : %s', te)
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                    msg=f"/msg {dnickname} addaccess [nickname] [level] [password]")

            case 'editaccess':
                # .editaccess [USER] [NEW_PASSWORD] [LEVEL]
                try:
                    user_new_level = 0

                    if len(cmd) < 3:
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                        msg=f"Right command : /msg {dnickname} editaccess [nickname] [NEWPASSWORD] [NEWLEVEL]")
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                        msg=f"level: from 1 to 4")
                        return None

                    if len(cmd) == 4:
                        user_new_level = int(cmd[3])
                        if user_new_level > 5:
                            await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg="Maximum authorized level is 5")
                            return None
                        if user_new_level == 0:
                            await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg="You must provide a valid level [1 to 4]")
                            return None

                    user_to_edit = cmd[1]
                    user_password = self.ctx.Utils.hash_password(cmd[2])
                    get_admin = self.ctx.Admin.get_admin(fromuser)

                    if get_admin is None:
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"This user {fromuser} has no Admin access")
                        return None

                    current_user = fromuser
                    current_user_level = get_admin.level

                    if current_user == user_to_edit:
                        user_new_level = get_admin.level

                    # Rechercher le user dans la base de données.
                    mes_donnees = {'user': user_to_edit}
                    query = f"SELECT user, level FROM {self.ctx.Config.TABLE_ADMIN} WHERE user = :user"
                    result = await self.ctx.Base.db_execute_query(query, mes_donnees)

                    is_user_exist = result.fetchone()
                    if not is_user_exist is None:

                        if current_user_level < int(is_user_exist[1]):
                            await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg="You are not allowed to edit this access")
                            return None

                        if current_user_level == int(is_user_exist[1]) and current_user != user_to_edit:
                            await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f" You can't edit access of a user with same level")
                            return None

                        # Le user existe dans la base de données
                        data_to_update = {'user': user_to_edit, 'password': user_password, 'level': user_new_level}
                        sql_update = f"UPDATE {self.ctx.Config.TABLE_ADMIN} SET level = :level, password = :password WHERE user = :user"
                        exec_query = await self.ctx.Base.db_execute_query(sql_update, data_to_update)
                        if exec_query.rowcount > 0:
                            await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f" User {user_to_edit} has been modified with level {str(user_new_level)}")
                            self.ctx.Admin.update_level(user_to_edit, user_new_level)
                        else:
                            await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f" Impossible de modifier l'utilisateur {str(user_new_level)}")

                except TypeError as te:
                    _logs.error('Type error : ', te)
                except ValueError as ve:
                    _logs.error('Value Error : ', ve)
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                    msg=f" {self.ctx.Config.SERVICE_PREFIX}editaccess [USER] [NEWPASSWORD] [NEWLEVEL]")

            case 'delaccess':
                # .delaccess [USER] [CONFIRMUSER]
                if len(cmd) < 3:
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"Right command : /msg {dnickname} delaccess [nickname] [CONFIRMNICKNAME]")
                    return None

                user_to_del = cmd[1]
                user_confirmation = cmd[2]

                if user_to_del != user_confirmation:
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"Les user ne sont pas les mêmes, tu dois confirmer le user que tu veux supprimer")
                    self.ctx.Logs.warning(f':{dnickname} NOTICE {fromuser} : Les user ne sont pas les mêmes, tu dois confirmer le user que tu veux supprimer')
                    return None

                get_admin = self.ctx.Admin.get_admin(fromuser)

                if get_admin is None:
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"This user {fromuser} has no admin access")
                    return None

                current_user_level = get_admin.level

                # Rechercher le user dans la base de données.
                mes_donnees = {'user': user_to_del}
                query = f"SELECT user, level FROM {self.ctx.Config.TABLE_ADMIN} WHERE user = :user"
                result = await self.ctx.Base.db_execute_query(query, mes_donnees)
                info_user = result.fetchone()

                if info_user:
                    level_user_to_del = info_user[1]
                    if current_user_level <= level_user_to_del:
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"You are not allowed to delete this access")
                        _logs.warning(f':{dnickname} NOTICE {fromuser} : You are not allowed to delete this access')
                        return None

                    data_to_delete = {'user': user_to_del}
                    sql_delete = f"DELETE FROM {self.ctx.Config.TABLE_ADMIN} WHERE user = :user"
                    exec_query = await self.ctx.Base.db_execute_query(sql_delete, data_to_delete)
                    if exec_query.rowcount > 0:
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"User {user_to_del} has been deleted !")
                        self.ctx.Admin.delete(user_to_del)
                    else:
                        await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"Impossible de supprimer l'utilisateur.")
                        _logs.warning(f":{dnickname} NOTICE {fromuser} : Impossible de supprimer l'utilisateur.")
                    return None

                return None

            case 'cert':
                # Syntax !cert
                try:
                    if len(cmd) < 2:
                        await self.Protocol.send_notice(dnickname, fromuser, f"Right command : /msg {dnickname} cert add")
                        await self.Protocol.send_notice(dnickname, fromuser, f"Right command : /msg {dnickname} cert del")
                        return None

                    admin_obj = self.ctx.Admin.get_admin(fromuser)
                    param = cmd[1] # add or del
                    match param:
                        case 'add':
                            if admin_obj:
                                if admin_obj.fingerprint is not None:
                                    query = f'UPDATE {self.ctx.Config.TABLE_ADMIN} SET fingerprint = :fingerprint WHERE user = :user'
                                    r = await self.ctx.Base.db_execute_query(query, {'fingerprint': admin_obj.fingerprint, 'user': admin_obj.account})
                                    if r.rowcount > 0:
                                        await self.Protocol.send_notice(dnickname, fromuser, f'[ {colors.green}CERT{colors.nogc} ] Your new fingerprint has been attached to your account. {admin_obj.fingerprint}')
                                    else:
                                        await self.Protocol.send_notice(dnickname, fromuser, f'[ {colors.red}CERT{colors.nogc} ] Impossible to add your fingerprint.{admin_obj.fingerprint}')
                                else:
                                    await self.Protocol.send_notice(dnickname, fromuser, f'[ {colors.red}CERT{colors.nogc} ] There is no fingerprint to add.')
                        case 'del':
                            if admin_obj:
                                query = f"UPDATE {self.ctx.Config.TABLE_ADMIN} SET fingerprint = :fingerprint WHERE user =:user"
                                r = await self.ctx.Base.db_execute_query(query, {'fingerprint': None, 'user': admin_obj.account})
                                if r.rowcount > 0:
                                    await self.Protocol.send_notice(dnickname, fromuser, f'[ {colors.green}CERT{colors.nogc} ] Your fingerprint has been removed from your account. {admin_obj.fingerprint}')
                                else:
                                    await self.Protocol.send_notice(dnickname, fromuser, f'[ {colors.red}CERT{colors.nogc} ] Impossible to remove your fingerprint.{admin_obj.fingerprint}')
                        case _:
                            await self.Protocol.send_notice(dnickname, fromuser, f"Right command : /msg {dnickname} cert add")
                            await self.Protocol.send_notice(dnickname, fromuser, f"Right command : /msg {dnickname} cert del")
                            return None

                except Exception as err:
                    _logs.error('General Error: %s', err, exc_info=True)

            case 'help':
                # Syntax. !help [module_name]
                module_name = str(cmd[1]) if len(cmd) == 2 else None
                await self.generate_help_menu(nickname=fromuser, module=module_name)
                return None
                
            case 'load':
                try:
                    # Load a module ex: .load mod_defender
                    if len(cmd) < 2:
                        await self.Protocol.send_notice(dnickname, fromuser, tr("Syntax. /msg %s %s MODULE_NAME", dnickname, command.upper()))
                        return None

                    mod_name = str(cmd[1])
                    await self.ctx.ModuleUtils.load_one_module(mod_name, fromuser)
                    return None
                except KeyError as ke:
                    _logs.error('Key Error: %s %s - list recieved: %s', ke, cmd)
                except Exception as err:
                    _logs.error('General Error: %s - list recieved: %s', err, cmd, exc_info=True)

            case 'unload':
                # unload mod_defender
                try:
                    # The module name. exemple: mod_defender
                    if len(cmd) < 2:
                        await self.Protocol.send_notice(dnickname, fromuser, tr("Syntax. /msg %s %s MODULE_NAME", dnickname, command.upper()))
                        return None

                    module_name = str(cmd[1]).lower()
                    await self.ctx.ModuleUtils.unload_one_module(module_name, False)
                    return None
                except Exception as err:
                    _logs.error('General Error: %s', err)

            case 'reload':
                # reload mod_defender
                # ==> mod_defender
                if len(cmd) < 2:
                    await self.Protocol.send_notice(dnickname, fromuser,
                                                    tr("Syntax. /msg %s %s MODULE_NAME", dnickname, command.upper()))
                    return None

                module_name = str(cmd[1]).lower()

                try:
                    await self.ctx.ModuleUtils.reload_one_module(module_name, fromuser)
                    utils.write_gc_to_file()
                    return None
                except Exception as err:
                    _logs.error('Something went wrong with a module you want to reload: %s',
                                        err, exc_info=True)
                    await self.Protocol.send_priv_msg(
                        nick_from=dnickname,
                        msg=f"Something went wrong with the module: {err}",
                        channel=dchanlog
                    )
                    await self.ctx.ModuleUtils.db_delete_module(module_name)

            case 'quit':
                try:
                    final_reason = ' '.join(cmd[1:])
                    await rehash.shutdown(self.ctx)
                    self.ctx.Base.execute_periodic_action()

                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=f"Arrêt du service {dnickname}"
                    )
                    self.signal = False
                    await self.Protocol.send_squit(server_id=self.ctx.Config.SERVEUR_ID,
                                                   server_link=self.ctx.Config.SERVEUR_LINK,
                                                   reason=final_reason)
                    _logs.info('Arrêt du server %s', dnickname)
                    self.ctx.Config.DEFENDER_RESTART = 0

                    if self.writer:
                        await self.writer.drain()
                        self.writer.close()
                        if not self.writer.is_closing():
                            self.writer.transport.abort()

                except IndexError as ie:
                    _logs.error('Index Error: %s', ie)
                except ConnectionResetError:
                    if self.writer:
                        if self.writer.is_closing():
                            _logs.debug('Defender stopped properly!')
                except ssl.SSLError as serr:
                    _logs.debug('Defender has ended with an SSL Error! - %s',
                                serr, exc_info=True)

            case 'restart':
                final_reason = ' '.join(cmd[1:])
                await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                msg=f"{dnickname.capitalize()} is going to restart!")
                await rehash.restart_service(self.ctx, final_reason)

                return None

            case 'rehash':
                await rehash.rehash_service(self.ctx, fromuser)
                return None

            case 'show_modules':
                _logs.debug('List of modules: %s',
                            ', '.join([module.module_name for module in self.ctx.ModuleUtils.model_get_loaded_modules()]))
                all_modules  = self.ctx.ModuleUtils.discover()
                loaded = False
                loaded_user: str = ''
                loaded_datetime: str = ''
                results = await self.ctx.Base.db_execute_query(f'SELECT datetime, user, module_name FROM {self.ctx.Config.TABLE_MODULE}')
                results = results.fetchall()

                for module in all_modules:
                    for loaded_mod in results:
                        if module == loaded_mod[2]:
                            loaded_datetime = loaded_mod[0]
                            loaded_user = loaded_mod[1]
                            loaded = True

                    if loaded:
                        await self.Protocol.send_notice(
                            nick_from=dnickname,
                            nick_to=fromuser,
                            msg=tr('%s - %sLoaded%s by %s on %s',
                                   module, colors.green, colors.nogc,
                                   loaded_user, loaded_datetime)
                        )
                        loaded = False
                    else:
                        await self.Protocol.send_notice(
                            nick_from=dnickname,
                            nick_to=fromuser,
                            msg=tr('%s - %sNot Loaded%s', module, colors.red, colors.nogc)
                        )
                return None

            case 'show_timers':
                if self.ctx.Base.running_timers:
                    for the_timer in self.ctx.Base.running_timers:
                        await self.Protocol.send_notice(
                            nick_from=dnickname,
                            nick_to=fromuser,
                            msg=f">> {the_timer.name} - {the_timer.is_alive()}"
                        )
                else:
                    await self.Protocol.send_notice(
                            nick_from=dnickname,
                            nick_to=fromuser,
                            msg="There is no timers that are running!"
                        )
                return None

            case 'show_threads':

                for thread in threading.enumerate():
                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=f">> Thread name: {thread.name} - Is alive: {thread.is_alive()} - Daemon: {thread.daemon}"
                    )

                return None

            case 'show_asyncio':
                for task in asyncio.all_tasks():
                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=f">> {task.get_name()} (active)"
                    )
                return None

            case 'show_channels':
                for chan in self.ctx.Channel.UID_CHANNEL_DB:
                    list_nicknames: list = []
                    for member in chan.members:
                        pattern = fr'[:|@|%|\+|~|\*]*'
                        parsed_uid = re.sub(pattern, '', member.uid)
                        list_nicknames.append(f'{self.ctx.User.get_nickname(parsed_uid)} | {member.level}')

                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=f"Channel: {chan.name} - Users: {list_nicknames} - CModes: {chan.mode}"
                    )

                return None

            case 'show_users':
                count_users = len(self.ctx.User.UID_DB)
                await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=f"Total Connected Users: {count_users}")
                for db_user in self.ctx.User.UID_DB:
                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=f"UID : {db_user.uid} - isWebirc: {db_user.isWebirc} - isWebSocket: {db_user.isWebsocket} - Nickname: {db_user.nickname} - Connection: {db_user.connexion_datetime}"
                    )
                return None

            case 'show_admins':
                for db_admin in self.ctx.Admin.UID_ADMIN_DB:
                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=f"UID : {db_admin.uid} - Nickname: {db_admin.nickname} - Account: {db_admin.account} - Level: {db_admin.level} - Language: {db_admin.language} - Connection: {db_admin.connexion_datetime}"
                    )
                return None

            case 'show_configuration':
                for key, value in self.ctx.Config.to_dict().items():
                    _configuration = f'{key} = ***********' if 'password' in key.lower() or 'rpc_users' in key.lower() else f'{key} = {value}'
                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=_configuration
                        )
                return None

            case 'show_cache':
                _cache_size = self.ctx.Settings.get_cache_size()

                for obj in self.ctx.ModuleUtils.DB_MODULES:
                    await self.Protocol.send_priv_msg(
                        nick_from=dnickname,
                        channel=dchanlog,
                        msg=f'{obj.module_header.name} | {obj.module_header.version} | {obj.module_header.author}'
                    )

                if _cache_size == 0:
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser, msg=tr("The cache is empty!"))
                    return None
               
                await self.Protocol.send_notice(nick_from=dnickname,
                                                nick_to=fromuser,
                                                msg=f"The cache is currently contains {_cache_size} value(s).")
                for key, value in self.ctx.Settings.show_cache().items():
                    await self.Protocol.send_notice(
                        nick_from=dnickname,
                        nick_to=fromuser,
                        msg=f"Key : {key} - Value: {value}"
                    )
                return None
            
            case 'clear_cache':
                _cache_size = self.ctx.Settings.get_cache_size()
                if _cache_size > 0:
                    self.ctx.Settings.clear_cache()
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                    msg=f"{_cache_size} value(s) has been cleared from the cache.")
                else:
                    await self.Protocol.send_notice(nick_from=dnickname, nick_to=fromuser,
                                                msg=tr("Nothing to clean. The cache is empty!"))

                del _cache_size
                return None

            case 'uptime':
                uptime = self.ctx.Utils.get_defender_uptime(self.ctx)
                await self.Protocol.send_notice(
                    nick_from=dnickname,
                    nick_to=fromuser,
                    msg=uptime
                )
                return None

            case 'copyright':
                await self.Protocol.send_notice(
                    nick_from=dnickname,
                    nick_to=fromuser,
                    msg=f">> Defender V{self.ctx.Config.CURRENT_VERSION} Developped by adator®."
                )
                return None

            case 'checkversion':
                self.ctx.DAsyncio.create_safe_task(self.thread_check_for_new_version(fromuser))
                return None

            case 'raw':
                raw_command = ' '.join(cmd[1:])
                await self.Protocol.send_raw(raw_command)
                return None

            case 'print_vars':
                with open('users.txt', 'w') as fw:
                    i = 1
                    for u in self.ctx.User.UID_DB:
                        w = fw.write(u.to_dict().__str__() + "\n")
                        self.ctx.Logs.debug(f" {i} - chars written {w}")
                        i += 1
                    await self.Protocol.send_priv_msg(dnickname, "Data written in users.txt file", dchanlog)
                
                with open('modules.txt', 'w') as fw:
                    i = 1
                    for u in self.ctx.ModuleUtils.DB_MODULES:
                        w = fw.write(u.module_header.to_dict().__str__() + "\n")
                        self.ctx.Logs.debug(f" {i} - chars written {w}")
                        i += 1
                    await self.Protocol.send_priv_msg(dnickname, "Data written in modules.txt file", dchanlog)

                with open('channels.txt', 'w') as fw:
                    i = 1
                    for u in self.ctx.Channel.UID_CHANNEL_DB:
                        w = fw.write(u.to_dict().__str__() + "\n")
                        self.ctx.Logs.debug(f" {i} - chars written {w}")
                        i += 1
                    await self.Protocol.send_priv_msg(dnickname, "Data written in channels.txt file", dchanlog)

                utils.write_gc_to_file()

                return None

            case 'start_rpc':
                self.ctx.DAsyncio.create_safe_task(self.ctx.RpcServer.start_rpc_server())
                return None

            case 'stop_rpc':
                self.ctx.DAsyncio.create_safe_task(self.ctx.RpcServer.stop_rpc_server())
                return None

            case _:
                return None
