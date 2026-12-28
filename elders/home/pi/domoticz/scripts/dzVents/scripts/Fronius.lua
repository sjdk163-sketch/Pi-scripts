-- Script to read solardata from FroniusAPI
-- Original Autor : Meulderg  http://www.domoticz.com/forum/viewtopic.php?t=15037#p119999
-- Changed to dzVents by glsf91
-- Date : 27-Jan-2019
-- Warning: Don't forget to setup the Local Networks otherwize the device counters won't get updated if site security is used.

return {
    active = true,
	logging = {
    	--level = domoticz.LOG_DEBUG, -- Uncomment to override the dzVents global logging setting and use debug
    	marker = 'Fronius'
	},
   on = {
      timer = {
         'every other minute'
      },
      httpResponses = { 'triggerFronius' }
   },
   execute = function(domoticz,item)
       
       	-- Variables to customize ------------------------------------------------
       	-- If you change the names of the sensor, also change it below
	local IPdomiticz = "192.168.1.151"    -- IP adress of the domoticz service + port 	
	local IPFronius = "192.168.1.180"		-- IP adress of the Fronius converter
	local idx_Fronius_Opbrengst = 42
	local idx_UDC = 47
    	local idx_UAC = 46
    	local idx_IDC = 49
    	local idx_IAC = 48
    	local idx_DAY_ENERGY = 43
    	local idx_YEAR_ENERGY = 44
    	local idx_TOTAL_ENERGY = 45

    	--Create Virtual Hardware via JSON script (Copy this URL manualy)
    	--Change IP, Port and name accordingly
    	--http://192.168.1.159:8080/json.htm?type=command&param=addhardware&htype=15&port=1&name=Fronius&enabled=true
    	
    	--Create Virtual sensors via JSON script (Copy these URL manual)
    	--Change IP, Port and idx (idx is of the previously created hardware ID) accordingly
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_Opbrengst&sensortype=18
    		--Above sensor needs to be manual adjusted to Type: Return.
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_Day_Energy&sensortype=248     Ander type ??
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_Year_Energy&sensortype=248    Ander type ??
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_Total_Energy&sensortype=248   Ander type ??
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_UAC&sensortype=4
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_UDC&sensortype=4
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_IAC&sensortype=19
    	--http://192.168.1.159:8080/json.htm?type=createvirtualsensor&idx=15&sensorname=Fronius_IDC&sensortype=19
    	
    	-- one-time load of the routines
    	--	JSON = (loadfile "C:\\Domoticz\\scripts\\lua\\json.lua")()		-- For Windows
		local json = assert(loadfile "/home/pi/domoticz/scripts/lua/JSON.lua")()	-- For Linux

        domoticz.log('Fronius script running', domoticz.LOG_DEBUG)

        if (item.isTimer) then
        	-- get current time & calculate sunrise and sunset.
        	time_now = os.date("*t")
        	minutes_now = time_now.min + time_now.hour * 60
        	
        	domoticz.log('Time in minutes: ' ..minutes_now, domoticz.LOG_DEBUG)
        	domoticz.log('Sunrise in minutes: ' ..timeofday['SunriseInMinutes'] - 60, domoticz.LOG_DEBUG)
        	domoticz.log('Sunset in minutes: ' ..timeofday['SunsetInMinutes'] + 60, domoticz.LOG_DEBUG)

        	-- Validation for sunrise and sunset.
        	if (minutes_now > timeofday['SunriseInMinutes'] - 30) and (minutes_now < timeofday['SunsetInMinutes'] + 30) then
                domoticz.log('Call Fronius url with callback', domoticz.LOG_DEBUG)
                -- ASYNC openUrl
                domoticz.openURL({
                    url = 'http://'..IPFronius..'/solar_api/v1/GetInverterRealtimeData.cgi?Scope=Device&DeviceId=1&DataCollection=CommonInverterData',
                    method = 'GET',
                    callback = 'triggerFronius'
                })
            else                
                domoticz.log('Fronius inverter Offline because of SunSet', domoticz.LOG_INFO) 
            end
        end

        if (item.isHTTPResponse and item.ok) then
            domoticz.log('Callback from url requested', domoticz.LOG_DEBUG)
            domoticz.log('Data: '..item.data, domoticz.LOG_DEBUG)
            
            -- we know it is json but dzVents cannot detect this if there is no correct Content-Type
            -- convert to Lua
            local jsonfroniusdata = domoticz.utils.fromJSON(item.data)
            -- json is now a Lua table

            if (jsonfroniusdata == nil) then
                domoticz.log('Fronius inverter data is empty', domoticz.LOG_ERROR) 
                return
            end

            -- request successfull ?
            if ( jsonfroniusdata.Head.Status.Code ~= 0 ) then
                domoticz.log('Fronius inverter head status code data is not 0', domoticz.LOG_ERROR) 
                domoticz.log('Status code: ' .. tostring(jsonfroniusdata.Head.Status.Code) .. ' Reason: ' .. tostring(jsonfroniusdata.Head.Status.Reason) .. ' User message: ' .. tostring(jsonfroniusdata.Head.Status.UserMessage), domoticz.LOG_ERROR) 
                return
            end


            local StatusCode = jsonfroniusdata.Body.Data.DeviceStatus.StatusCode 
            domoticz.log('json froniusdata Statuscode: '..StatusCode, domoticz.LOG_DEBUG) 
            
            if ( StatusCode == 7) then --Fronius converter is Running 
            		
    		local DAY_ENERGY	= jsonfroniusdata.Body.Data.DAY_ENERGY.Value
    		local YEAR_ENERGY	= jsonfroniusdata.Body.Data.YEAR_ENERGY.Value
    		local TOTAL_ENERGY	= jsonfroniusdata.Body.Data.TOTAL_ENERGY.Value
    		local PAC 			= jsonfroniusdata.Body.Data.PAC.Value
    		local UDC			= jsonfroniusdata.Body.Data.UDC.Value
    		local UAC			= jsonfroniusdata.Body.Data.UAC.Value
    		local IDC			= jsonfroniusdata.Body.Data.IDC.Value
    		local IAC			= jsonfroniusdata.Body.Data.IAC.Value

		domoticz.log('PAC: '..PAC, domoticz.LOG_DEBUG)
                domoticz.log('Day Energy: '..DAY_ENERGY, domoticz.LOG_DEBUG)
                domoticz.log('Year Energy: '..YEAR_ENERGY, domoticz.LOG_DEBUG)
                domoticz.log('Total Energy: '..TOTAL_ENERGY, domoticz.LOG_DEBUG)
                domoticz.log('UDC: '..UDC, domoticz.LOG_DEBUG)
                domoticz.log('UAC: '..UAC, domoticz.LOG_DEBUG)
                domoticz.log('IDC: '..IDC, domoticz.LOG_DEBUG)
                domoticz.log('IAC: '..IAC, domoticz.LOG_DEBUG)
                
                -- domoticz.devices('Fronius_UDC').updateVoltage(UDC)
                -- domoticz.devices('Fronius_UAC').updateVoltage(UAC)
                -- domoticz.devices('Fronius_IDC').updateCurrent(IDC)
                -- domoticz.devices('Fronius_IAC').updateCurrent(IAC)
                -- domoticz.devices('Fronius_Day_Energy').updateEnergy(DAY_ENERGY)
                -- domoticz.devices('Fronius_Year_Energy').updateEnergy(YEAR_ENERGY)
                -- domoticz.devices('Fronius_Total_Energy').updateEnergy(TOTAL_ENERGY)
                -- domoticz.devices('Fronius_Opbrengst').updateElectricity(PAC,DAY_ENERGY)

                -- to trigger also influxdb update. replaced with the url
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_UDC..'&nvalue=0&svalue='..UDC)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_IDC..'&nvalue=0&svalue='..IDC)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_UAC..'&nvalue=0&svalue='..UAC)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_IAC..'&nvalue=0&svalue='..IAC)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_DAY_ENERGY..'&nvalue=0&svalue='..DAY_ENERGY)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_YEAR_ENERGY..'&nvalue=0&svalue='..YEAR_ENERGY)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_TOTAL_ENERGY..'&nvalue=0&svalue='..TOTAL_ENERGY)
                -- domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_Fronius_Opbrengst..'&nvalue=0&svalue='..PAC..';'..DAY_ENERGY)

            else
		domoticz.log('Fronius converter state (Statuscode:'..StatusCode..') other than running', domoticz.LOG_INFO) 
		local UDC = 0	local UAC = 0	local IDC = 0	local IAC = 0

                --domoticz.devices('Fronius_UDC').updateVoltage(0)
                --domoticz.devices('Fronius_UAC').updateVoltage(0)
                --domoticz.devices('Fronius_IDC').updateCurrent(0)
                --domoticz.devices('Fronius_IAC').updateCurrent(0)
  
                -- to trigger also influxdb update. replaced with the url
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_UDC..'&nvalue=0&svalue='..UDC)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_IDC..'&nvalue=0&svalue='..IDC)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_UAC..'&nvalue=0&svalue='..UAC)
                domoticz.openURL('http://'..IPdomiticz..':8080/json.htm?type=command&param=udevice&idx='..idx_IAC..'&nvalue=0&svalue='..IAC)
            end

        end
    end

}
