from re import sub
from typing import Any, TYPE_CHECKING
from datetime import datetime
from core.definition import MUser

if TYPE_CHECKING:
    from core.loader import Loader

class User:

    @property
    def current_user(self) -> MUser:
        return self._current_user

    @current_user.setter
    def current_user(self, muser: MUser) -> None:
        self._current_user = muser

    def __init__(self, loader: 'Loader'):
        self._ctx = loader
        self._current_user: MUser
        self.UID_DB: list[MUser] = []

    def init_defender_user(self) -> bool:
        """Create for the first time the Service user into UID_DB

        Returns:
            bool: True if success.
        """
        
        _result = self.insert(MUser(
            uid=self._ctx.Config.SERVICE_ID,
            nickname=self._ctx.Config.SERVICE_NICKNAME,
            username=self._ctx.Config.SERVICE_USERNAME,
            realname=self._ctx.Config.SERVICE_REALNAME,
            hostname=self._ctx.Config.SERVICE_HOST,
            umodes=self._ctx.Config.SERVICE_SMODES,
            vhost='',
            fingerprint='',
            tls_cipher='',
            isWebirc=False,
            isWebsocket=False,
            remote_ip=self._ctx.Config.SERVICE_IP,
            score_connexion=1000,
            geoip='FR'
        ))

        if _result:
            self._ctx.Logs.debug('Service User created successfully %s, %s, %s, %s',
                                 self._ctx.Config.SERVICE_ID,
                                 self._ctx.Config.SERVICE_NICKNAME,
                                 self._ctx.Config.SERVICE_USERNAME,
                                 self._ctx.Config.SERVICE_REALNAME)
        else:
            self._ctx.Logs.critical('Service User not created %s, %s, %s, %s',
                                 self._ctx.Config.SERVICE_ID,
                                 self._ctx.Config.SERVICE_NICKNAME,
                                 self._ctx.Config.SERVICE_USERNAME,
                                 self._ctx.Config.SERVICE_REALNAME)

        return _result

    def insert(self, new_user: MUser) -> bool:
        """Insert a new User object

        Args:
            new_user (UserModel): New userModel object

        Returns:
            bool: True if inserted
        """

        user_obj = self.get_user(new_user.uid)
        if not user_obj is None:
            # User already created return False
            return False

        self.UID_DB.append(new_user)

        return True

    def update_nickname(self, uid: str, new_nickname: str) -> bool:
        """Update the nickname starting from the UID

        Args:
            uid (str): UID of the user
            new_nickname (str): New nickname

        Returns:
            bool: True if updated
        """
        user_obj = self.get_user(uidornickname=uid)

        if user_obj is None:
            return False

        user_obj.nickname = new_nickname
        self._ctx.Logs.debug("UID (%s) has benn update with new nickname (%s).", uid, new_nickname)
        return True

    def update_mode(self, uidornickname: str, modes: str) -> bool:
        """Updating user mode

        Args:
            uidornickname (str): The UID or Nickname of the user
            modes (str): new modes to update

        Returns:
            bool: True if user mode has been updaed
        """
        user_obj = self.get_user(uidornickname=uidornickname)

        if user_obj is None:
            return False

        action = modes[0]
        new_modes = modes[1:]

        existing_umodes = user_obj.umodes
        umodes = user_obj.umodes

        if action == '+':
            for nm in new_modes:
                if nm not in existing_umodes:
                    umodes += nm

        elif action == '-':
            for nm in new_modes:
                if nm in existing_umodes:
                    umodes = umodes.replace(nm, '')
        else:
            return False

        liste_umodes = list(umodes)
        final_umodes_liste = [x for x in self._ctx.Base.Settings.PROTOCTL_USER_MODES if x in liste_umodes]
        final_umodes = ''.join(final_umodes_liste)

        user_obj.umodes = f"+{final_umodes}"

        return True

    def delete(self, uid: str) -> bool:
        """Delete the User starting from the UID

        Args:
            uid (str): UID of the user

        Returns:
            bool: True if deleted
        """

        user_obj = self.get_user(uidornickname=uid)

        if user_obj is None:
            return False

        self.UID_DB.remove(user_obj)

        return True

    def get_user(self, uidornickname: str) -> MUser | None:
        """Get The User Object model

        Args:
            uidornickname (str): UID or Nickname

        Returns:
            UserModel|None: The UserModel Object | None
        """
        for record in self.UID_DB:
            if record.uid == uidornickname:
                self.current_user = record
                return record
            elif record.nickname == uidornickname:
                self.current_user = record
                return record

        return None

    def get_uid(self, uidornickname:str) -> str | None:
        """Get the UID of the user starting from the UID or the Nickname

        Args:
            uidornickname (str): UID or Nickname

        Returns:
            str|None: Return the UID
        """

        user_obj = self.get_user(uidornickname=uidornickname)

        if user_obj is None:
            return None

        self.current_user = user_obj
        return user_obj.uid

    def get_nickname(self, uidornickname:str) -> str | None:
        """Get the Nickname starting from UID or the nickname

        Args:
            uidornickname (str): UID or Nickname of the user

        Returns:
            str|None: the nickname
        """
        user_obj = self.get_user(uidornickname=uidornickname)

        if user_obj is None:
            return None

        self.current_user = user_obj
        return user_obj.nickname

    def get_user_asdict(self, uidornickname: str) -> dict[str, Any] | None:
        """Transform User Object to a dictionary

        Args:
            uidornickname (str): The UID or The nickname

        Returns:
            Union[dict[str, any], None]: User Object as a dictionary or None
        """
        user_obj = self.get_user(uidornickname=uidornickname)

        if user_obj is None:
            return None

        return user_obj.to_dict()

    def get_users_from_remote_ip(self, remote_ip: str) -> list[MUser]:

        _list_users: list[MUser] = []
        
        for u in self.UID_DB:
            if u.remote_ip == remote_ip:
                _list_users.append(u)

        return _list_users

    def get_all_users(self) -> list[MUser]:
        """Get a list of all users.

        Returns:
            UID_DB: It returns the instance of UID_DB
        """
        return self.UID_DB

    def is_exist(self, uidornickname: str) -> bool:
        """Check if the UID or the nickname exist in the USER DB

        Args:
            uidornickname (str): The UID or the NICKNAME

        Returns:
            bool: True if exist
        """
        user_obj = self.get_user(uidornickname=uidornickname)

        if user_obj is None:
            return False

        return True

    def get_user_uptime_in_minutes(self, uidornickname: str) -> float:
        """Retourne depuis quand l'utilisateur est connecté (in minutes).

        Args:
            uidornickname (str): The uid or le nickname

        Returns:
            int: How long in minutes has the user been connected?
        """

        get_user = self.get_user(uidornickname)
        if get_user is None:
            return 0

        # Convertir la date enregistrée dans UID_DB en un objet {datetime}
        _connected_datetime = get_user.connexion_datetime

        if isinstance(_connected_datetime, datetime):
            connected_time = _connected_datetime
        else:
            connected_time = datetime.strptime(str(_connected_datetime), "%Y-%m-%d %H:%M:%S.%f")

        # What time is it ?
        current_datetime = datetime.now()

        uptime = current_datetime - connected_time
        convert_to_minutes = uptime.seconds / 60
        uptime_minutes = round(number=convert_to_minutes, ndigits=2)

        return uptime_minutes

    @staticmethod
    def clean_uid(uid: str) -> str | None:
        """Clean UID by removing @ / % / + / ~ / * / :

        Args:
            uid (str): The UID to clean

        Returns:
            str: Clean UID without any sign
        """

        pattern = fr'[:|@|%|\+|~|\*]*'
        parsed_uid = sub(pattern, '', uid)

        if not parsed_uid:
            return None

        return parsed_uid
